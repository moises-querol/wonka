from __future__ import annotations

import json
import re
from subprocess import CompletedProcess
from typing import Any

import pytest
from fake_github import FakeGitHub
from helpers import (
    FakeAgentRuns,
    Step,
    StoredPlan,
    assert_timed_in_order,
    configure,
    failed,
    fenced,
    publish_first,
    read_log,
    steps,
    verdict,
    writes,
)
from langchain_core.tools import BaseTool

from wonka import cli
from wonka.apply.review import LESSONS_CRITERION, SECURITY_CRITERION
from wonka.git import Check, Comment, IssueReference
from wonka.lessons import MAX_LESSONS, Lessons
from wonka.store import Lesson
from wonka.workspace.log import LessonKind

FORMAT = "- Always run `ruff format` before finishing."
CHANGELOG = "- Always update CHANGELOG.md for a user-facing change."
SLUG = "acme/widgets"
NAME = f"the implement lessons of {SLUG}"


def stored(plan: StoredPlan, kind: LessonKind) -> list[str]:
    """The lessons of `kind` the store keeps for the issue's repository."""
    return Lessons(plan.workspace.store, SLUG).read(kind)


def _record(line: str) -> Lesson:
    """A lesson as `line` shows it: learned on the issue it names, if any."""
    found = re.fullmatch(r"(?P<text>.*) \(#(?P<number>\d+)\)", line)
    if found is None:
        return Lesson(line, "person")
    source = IssueReference("acme", "widgets", int(found["number"]))
    return Lesson(found["text"], "learned", source)


def seed(plan: StoredPlan, kind: LessonKind, lessons: list[str]) -> None:
    records = [_record(line) for line in lessons]
    plan.workspace.store.add_lessons(SLUG, kind, lambda existing: records)


def fenced_lessons(request: str, kind: str) -> str:
    opening = f'<lessons kind="{kind}">\n'
    start = request.index(opening) + len(opening)
    return request[start : request.index("\n</lessons>", start)]


def lesson_requests(agent_runs: FakeAgentRuns) -> list[str]:
    return [request for name, request in agent_runs.model.calls if name == "lessons.md"]


def lessons_verdict(met: bool = True) -> Step:
    def step(tools: dict[str, BaseTool]) -> str:
        verdict()(tools)
        tools["record_criterion"].invoke(
            {"criterion": LESSONS_CRITERION, "met": met, "evidence": "checked"}
        )
        return "Reviewed."

    return step


def test_a_run_without_trouble_learns_nothing(
    plan: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    publish_first(plan, agent_runs)

    assert lesson_requests(agent_runs) == []
    assert stored(plan, "implement") == []
    assert "lessons" not in read_log(plan)["runs"][0]


def test_a_blocked_round_teaches_an_implement_lesson(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    suite_results.append(failed("E   would reformat feature.py"))
    agent_runs.model.answers["lessons.md"] = f"{FORMAT}\ncovered: - Never x."
    agent_runs.script = [
        writes("feature.py", report="First attempt."),
        writes("feature.py", "VALUE = 2\n", "Formatted."),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    (request,) = lesson_requests(agent_runs)
    assert request.startswith("Write implement lessons.")
    assert "No lessons of this kind were learned yet." in request
    history = json.loads(fenced(request, "audit_log"))
    assert [item["input"] for item in history["rounds"]] == [
        "plan",
        "test_failures",
        "refactor",
    ]
    learned = f"{FORMAT} (#42)"
    assert stored(plan, "implement") == [learned]
    assert stored(plan, "review") == []
    logged = steps(capsys.readouterr().out)
    assert f"lessons: learned 1, added to {NAME}" in logged
    assert f"lessons: {learned}" not in logged
    run = read_log(plan)["runs"][0]
    assert run["lessons"] == [{"kind": "implement", "lesson": learned}]
    assert [call["purpose"] for call in run["model_calls"]] == [
        "pull_request",
        "lessons",
    ]


def test_a_failed_run_is_learned_from_once_a_later_run_publishes(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
) -> None:
    configure("[apply]\nmax_rounds = 1\n")
    suite_results.append(failed("first failure"))
    agent_runs.script = [writes("feature.py")]
    assert cli.main(["apply", str(plan)]) == 1
    assert lesson_requests(agent_runs) == []

    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]
    assert cli.main(["apply", str(plan)]) == 0

    (request,) = lesson_requests(agent_runs)
    history = json.loads(fenced(request, "audit_log"))
    assert [(item["run"], item["input"]) for item in history["rounds"]] == [
        (1, "plan"),
        (2, "resume"),
        (2, "refactor"),
    ]


def test_review_comments_teach_a_review_lesson_the_review_then_checks(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(
            1, "conversation", "maintainer", "OWNER", "Add a changelog entry.", "t1"
        )
    ]
    agent_runs.model.answers["lessons.md"] = CHANGELOG
    agent_runs.script = [writes("CHANGELOG.md", "- Feature\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    (request,) = lesson_requests(agent_runs)
    assert request.startswith("Write review lessons.")
    assert "Add a changelog entry." in fenced(request, "comment")
    learned = f"{CHANGELOG} (#42)"
    assert stored(plan, "review") == [learned]
    assert read_log(plan)["runs"][1]["lessons"] == [
        {"kind": "review", "lesson": learned}
    ]

    agent_runs.forget()
    plan.write_text(plan.read_text() + "\nOne more step.\n")
    agent_runs.script = [writes("feature.py", "VALUE = 3\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 1

    review_request = agent_runs.requests[1]
    assert fenced_lessons(review_request, "review") == learned
    unmet = read_log(plan)["runs"][2]["rounds"][0]["review"]["criteria"][-1]
    assert unmet == {
        "criterion": LESSONS_CRITERION,
        "met": False,
        "evidence": "The review recorded no verdict on this criterion.",
    }


def test_lessons_reach_the_planning_implementation_and_refactor_agents(
    plan: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    seed(plan, "implement", [FORMAT])
    seed(plan, "review", [CHANGELOG])

    assert cli.main(["plan", "https://github.com/acme/widgets/issues/42"]) == 0
    agent_runs.script = [
        writes("feature.py"),
        lessons_verdict(),
        lambda tools: "Clean.",
    ]
    assert cli.main(["apply", str(plan)]) == 0

    planning, implementation, review, refactor = agent_runs.requests
    for request in (planning, implementation, refactor):
        assert fenced_lessons(request, "implement") == FORMAT
        assert fenced_lessons(request, "review") == CHANGELOG
    assert 'kind="implement"' not in review
    assert fenced_lessons(review, "review") == CHANGELOG
    criteria = read_log(plan)["runs"][0]["rounds"][0]["review"]["criteria"]
    assert [item["criterion"] for item in criteria] == [
        "The feature works",
        SECURITY_CRITERION,
        LESSONS_CRITERION,
    ]


def test_full_lessons_are_not_added_to(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(plan, "implement", [f"- Never break rule {n}." for n in range(MAX_LESSONS)])
    suite_results.append(failed("broken"))
    agent_runs.script = [writes("feature.py"), writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert lesson_requests(agent_runs) == []
    assert f"Wonka holds {MAX_LESSONS} of {NAME}" in capsys.readouterr().err


def test_full_lessons_compile_their_older_ones_to_learn_a_new_one(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
) -> None:
    seed(
        plan,
        "implement",
        [f"- Never break rule {n}. (#{n})" for n in range(MAX_LESSONS)],
    )
    suite_results.append(failed("broken"))
    agent_runs.model.answers["compile_lessons.md"] = "- Never break rules 0 to 19."
    agent_runs.model.answers["lessons.md"] = FORMAT
    agent_runs.script = [writes("feature.py"), writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    (request,) = [
        request
        for name, request in agent_runs.model.calls
        if name == "compile_lessons.md"
    ]
    assert request.startswith("Write implement lessons.")
    assert "into at most 10" in request
    assert fenced_lessons(request, "older").splitlines()[0] == (
        "- Never break rule 0. (#0)"
    )
    lines = stored(plan, "implement")
    assert lines[0] == "- Never break rules 0 to 19. (compiled)"
    assert lines[1] == "- Never break rule 20. (#20)"
    assert lines[-1] == f"{FORMAT} (#42)"
    assert len(lines) == 22
    archive = plan.workspace.store.archived_lessons(SLUG, "implement")
    assert len(archive) == 20
    calls = [
        call
        for call in read_log(plan)["runs"][0]["model_calls"]
        if call["purpose"] == "lessons"
    ]
    assert len(calls) == 2
    assert_timed_in_order(*calls)


def test_failed_ci_checks_teach_an_implement_lesson(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    github.check_runs = [Check(1, "lint", "completed", "failure", actions=True)]
    github.logs = {1: "feature.py:1:1: E501 line too long"}
    agent_runs.model.answers["lessons.md"] = FORMAT
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    (request,) = lesson_requests(agent_runs)
    assert request.startswith("Write implement lessons.")
    assert "E501 line too long" in fenced(request, "ci_check")
    assert stored(plan, "implement") == [f"{FORMAT} (#42)"]


@pytest.fixture
def stalled(plan: StoredPlan, agent_runs: FakeAgentRuns) -> StoredPlan:
    """A plan whose work was published unfinished, its review blocking it."""
    unmet = verdict(False, "Docs are updated", "README has no section")
    agent_runs.script = [writes("feature.py"), unmet, lambda tools: "Stuck.", unmet]
    assert cli.main(["apply", str(plan)]) == 1
    assert lesson_requests(agent_runs) == []
    return plan


@pytest.mark.parametrize("command", ["apply", "clean"])
def test_unfinished_work_teaches_implement_lessons_once_its_pull_request_merges(
    stalled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    agent_runs.model.answers["lessons.md"] = FORMAT
    github.pull_request_states[read_log(stalled)["pull_request"]["number"]] = "merged"
    capsys.readouterr()

    arguments = ["apply", str(stalled)] if command == "apply" else ["clean"]
    assert cli.main(arguments) == 0

    (request,) = lesson_requests(agent_runs)
    assert request.startswith("Write implement lessons.")
    assert "a person finished the work and merged its pull request" in request
    history = json.loads(fenced(request, "audit_log"))
    assert {item["run"] for item in history["rounds"]} == {1}
    learned = f"{FORMAT} (#42)"
    assert stored(stalled, "implement") == [learned]
    assert stored(stalled, "review") == []
    logged = steps(capsys.readouterr().out)
    assert f"lessons: learned 1, added to {NAME}" in logged
    log = read_log(stalled)
    assert log["status"] == "merged"
    assert log["merged_lessons"] == [{"kind": "implement", "lesson": learned}]

    # Neither command learns from the same pull request again.
    assert cli.main(["apply", str(stalled)]) == 0
    assert cli.main(["clean"]) == 0
    assert len(lesson_requests(agent_runs)) == 1


@pytest.mark.parametrize("command", ["apply", "clean"])
def test_unfinished_work_whose_pull_request_closed_teaches_nothing(
    stalled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, command: str
) -> None:
    agent_runs.model.answers["lessons.md"] = FORMAT
    github.pull_request_states[read_log(stalled)["pull_request"]["number"]] = "closed"

    arguments = ["apply", str(stalled)] if command == "apply" else ["clean"]
    assert cli.main(arguments) == 0

    assert lesson_requests(agent_runs) == []
    assert stored(stalled, "implement") == []
    assert "merged_lessons" not in read_log(stalled)


def test_a_failed_lesson_after_a_merge_keeps_the_clone_for_the_next_clean(
    stalled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.pull_request_states[read_log(stalled)["pull_request"]["number"]] = "merged"
    invoke = agent_runs.model.invoke
    down = [True]

    def maybe_down(messages: Any) -> Any:
        if down:
            raise RuntimeError("the model is down")
        return invoke(messages)

    monkeypatch.setattr(agent_runs.model, "invoke", maybe_down)

    assert cli.main(["clean"]) == 0

    assert "the model is down" in capsys.readouterr().err
    assert (stalled.parent / "repo").exists()
    assert "merged_lessons" not in read_log(stalled)
    assert read_log(stalled)["status"] == "pr_open"

    down.clear()
    agent_runs.model.answers["lessons.md"] = FORMAT
    assert cli.main(["clean"]) == 0
    assert not (stalled.parent / "repo").exists()
    assert len(read_log(stalled)["merged_lessons"]) == 1


def test_without_lessons_a_blocked_round_teaches_nothing(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
) -> None:
    configure("[retention]\nlessons = false\n")
    suite_results.append(failed("E   would reformat feature.py"))
    agent_runs.model.answers["lessons.md"] = FORMAT
    agent_runs.script = [
        writes("feature.py", report="First attempt."),
        writes("feature.py", "VALUE = 2\n", "Formatted."),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert lesson_requests(agent_runs) == []
    assert stored(plan, "implement") == []
    assert "lessons" not in read_log(plan)["runs"][0]


def test_without_lessons_no_agent_is_given_the_kept_ones(
    plan: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    configure("[retention]\nlessons = false\n")
    seed(plan, "implement", [FORMAT])
    seed(plan, "review", [CHANGELOG])

    assert cli.main(["plan", "https://github.com/acme/widgets/issues/42"]) == 0
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]
    assert cli.main(["apply", str(plan)]) == 0

    assert agent_runs.requests
    for request in agent_runs.requests:
        assert "<lessons" not in request


def test_without_lessons_a_merge_teaches_nothing_and_its_clone_goes(
    stalled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure("[retention]\nlessons = false\n")
    agent_runs.model.answers["lessons.md"] = FORMAT
    github.pull_request_states[read_log(stalled)["pull_request"]["number"]] = "merged"

    assert cli.main(["apply", str(stalled)]) == 0

    assert lesson_requests(agent_runs) == []
    assert stored(stalled, "implement") == []
    assert read_log(stalled)["status"] == "merged"
    assert not stalled.parent.exists()

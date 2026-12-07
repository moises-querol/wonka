from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub
from helpers import (
    BRANCH,
    FakeAgentRuns,
    Step,
    StoredPlan,
    assert_timed_in_order,
    configure,
    failed,
    fenced,
    git,
    publish_first,
    read_log,
    subjects,
    verdict,
    write_log,
    writes,
)
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool

from wonka import cli
from wonka.git import Comment

RESOLVED = "VALUE = 9\nOTHER = 1\n"


@pytest.fixture
def conflicted(
    plan: StoredPlan, agent_runs: FakeAgentRuns, push_to_origin: Callable[..., None]
) -> StoredPlan:
    """A published plan whose branch now conflicts with the default branch."""
    publish_first(plan, agent_runs)
    push_to_origin("feature.py", "VALUE = 9\n")
    agent_runs.forget()
    return plan


def test_conflicts_with_the_default_branch_are_resolved_checked_and_pushed(
    conflicted: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    agent_runs.script = [
        writes("feature.py", RESOLVED, "Kept both values."),
        verdict(),
    ]

    assert cli.main(["apply", str(conflicted)]) == 0

    rebase_request, review_request = agent_runs.requests
    assert rebase_request.startswith("Rebasing the branch onto main, the base branch")
    assert fenced(rebase_request, "changed_files") == "- feature.py"
    assert "+VALUE = 1" in fenced(rebase_request, "diff")
    conflicts = fenced(rebase_request, "conflicts")
    assert conflicts.startswith("feature.py, lines 1 to ")
    assert "<<<<<<<" in conflicts
    assert "VALUE = 9" in conflicts
    rebase_tools = [item.name for item in agent_runs.created[0]["tools"]]
    assert "edit_file" in rebase_tools
    assert "run_command" not in rebase_tools
    assert (
        "any change of the branch you had to adapt or drop.\n"
        in agent_runs.created[0]["system_prompt"]
    )
    assert "<audit_log>" not in review_request
    assert json.loads(fenced(review_request, "earlier_verdicts"))[0]["met"] is True
    assert "How the rebase changed the branch's commits" in review_request
    assert "+OTHER = 1" in review_request
    assert git(origin, "show", f"{BRANCH}:feature.py") == RESOLVED.strip()
    git(origin, "merge-base", "--is-ancestor", "main", BRANCH)
    assert len(github.created) == 1
    run = read_log(conflicted)["runs"][1]
    assert (run["trigger"], run["outcome"]) == ("conflicts", "published")
    assert [
        (step["files"], step["attempt"], step["resolved"], step["report"])
        for step in run["rebase"]
    ] == [(["feature.py"], 1, True, "Kept both values.")]
    assert [(entry["input"], entry["tool_calls"]) for entry in run["rounds"]] == [
        ("conflicts_check", [])
    ]
    assert "model" not in run["rounds"][0]
    assert run["rounds"][0]["review"]["passed"] is True
    assert_timed_in_order(*run["rebase"])
    assert "refactor" not in run


def test_an_implementation_round_fixes_what_resolved_conflicts_broke(
    conflicted: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [
        writes("feature.py", RESOLVED, "Kept both values."),
        verdict(met=False),
        writes("feature.py", RESOLVED + "# fixed\n", "Fixed it."),
        verdict(),
    ]

    assert cli.main(["apply", str(conflicted)]) == 0

    round_request = agent_runs.requests[2]
    assert round_request.startswith(
        "The plan is implemented and its pull request is open. The branch was "
        "just brought up to date with the base branch"
    )
    run = read_log(conflicted)["runs"][1]
    assert [entry["input"] for entry in run["rounds"]] == [
        "conflicts_check",
        "conflicts",
    ]
    assert run["outcome"] == "published"


@pytest.fixture
def stalled_conflicted(
    plan: StoredPlan, agent_runs: FakeAgentRuns, push_to_origin: Callable[..., None]
) -> StoredPlan:
    """A plan published unfinished, whose branch now conflicts with main."""
    unmet = verdict(False, "Docs are updated", "README has no section")
    agent_runs.script = [writes("feature.py"), unmet, lambda tools: "Stuck.", unmet]
    assert cli.main(["apply", str(plan)]) == 1
    push_to_origin("feature.py", "VALUE = 9\n")
    agent_runs.forget()
    return plan


def test_unfinished_work_whose_tests_pass_after_the_update_is_only_pushed(
    stalled_conflicted: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = read_log(stalled_conflicted)
    agent_runs.script = [writes("feature.py", RESOLVED, "Kept both values.")]
    capsys.readouterr()

    assert cli.main(["apply", str(stalled_conflicted)]) == 0

    (rebase_request,) = agent_runs.requests
    assert rebase_request.startswith("Rebasing the branch onto main")
    assert git(origin, "show", f"{BRANCH}:feature.py") == RESOLVED.strip()
    assert len(github.created) == 1
    log = read_log(stalled_conflicted)
    run = log["runs"][-1]
    assert (run["trigger"], run["outcome"], run["rounds"]) == (
        "conflicts",
        "updated",
        [],
    )
    assert [step["resolved"] for step in run["rebase"]] == [True]
    assert run["tests"]["exit_code"] == 0
    assert_timed_in_order(*run["rebase"], run["tests"])
    for key in ("status", "criteria", "draft_state", "pull_request"):
        assert log[key] == before[key]
    assert "its pull request stays a draft" in capsys.readouterr().out


def test_unfinished_work_whose_tests_fail_after_the_update_runs_the_rounds(
    stalled_conflicted: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
) -> None:
    suite_results.extend([failed("E   assert broken"), failed("E   assert broken")])
    agent_runs.script = [
        writes("feature.py", RESOLVED, "Kept both values."),
        lambda tools: "Fixed the test.",
        verdict(),
    ]

    assert cli.main(["apply", str(stalled_conflicted)]) == 0

    _, round_request, _ = agent_runs.requests
    assert round_request.startswith("The plan is implemented and its pull request")
    run = read_log(stalled_conflicted)["runs"][-1]
    assert run["tests"]["exit_code"] == 1
    assert (run["outcome"], len(run["rounds"])) == ("published", 2)


def test_conflict_markers_left_behind_get_another_attempt(
    conflicted: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [
        lambda tools: "Tried.",
        writes("feature.py", RESOLVED),
        verdict(),
    ]

    assert cli.main(["apply", str(conflicted)]) == 0

    assert "An earlier attempt left conflict markers" not in agent_runs.requests[0]
    assert "An earlier attempt left conflict markers" in agent_runs.requests[1]
    steps = read_log(conflicted)["runs"][1]["rebase"]
    assert [(step["attempt"], step["resolved"]) for step in steps] == [
        (1, False),
        (2, True),
    ]


def test_conflicts_that_stay_unresolved_fail_the_run_and_leave_the_branch(
    conflicted: StoredPlan,
    agent_runs: FakeAgentRuns,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[apply]\nmax_rounds = 2\n")
    pushed = git(origin, "rev-parse", BRANCH)
    agent_runs.script = [lambda tools: "Tried.", lambda tools: "Tried again."]

    assert cli.main(["apply", str(conflicted)]) == 1

    assert (
        "The conflicts of 'feat: add the feature (#42)' with main "
        "are still unresolved in: feature.py."
    ) in capsys.readouterr().err
    assert len(agent_runs.requests) == 2
    assert git(origin, "rev-parse", BRANCH) == pushed
    clone = conflicted.parent / "repo"
    assert not (clone / ".git" / "rebase-merge").exists()
    assert (clone / "feature.py").read_text() == "VALUE = 1\n"
    log = read_log(conflicted)
    assert log["status"] == "failed"
    run = log["runs"][1]
    assert (run["outcome"], run["rounds"]) == ("failed", [])
    assert [step["resolved"] for step in run["rebase"]] == [False, False]


def test_conflicts_are_resolved_before_review_comments_are_addressed(
    conflicted: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename it.", "t1")
    ]
    agent_runs.script = [
        writes("feature.py", RESOLVED),
        writes("feature.py", "RENAMED = 9\n"),
        verdict(),
    ]

    assert cli.main(["apply", str(conflicted)]) == 0

    assert agent_runs.requests[1].startswith("The plan is implemented and its pull")
    assert "Rename it." in agent_runs.requests[1]
    assert subjects(origin)[0] == "fix: address review comments (#42)"
    run = read_log(conflicted)["runs"][1]
    assert run["trigger"] == "pr_comments"
    assert run["rebase"][0]["resolved"] is True
    assert len(github.replies) == 1


def test_a_merge_update_resolves_conflicts_and_pushes_without_force(
    conflicted: StoredPlan, agent_runs: FakeAgentRuns, origin: Path
) -> None:
    configure('[github]\nbranch_update = "merge"\n')
    pushed = git(origin, "rev-parse", BRANCH)
    upstream = git(origin, "rev-parse", "main")
    agent_runs.script = [
        writes("feature.py", RESOLVED, "Kept both values."),
        verdict(),
    ]

    assert cli.main(["apply", str(conflicted)]) == 0

    request = agent_runs.requests[0]
    assert request.startswith("Merging main, the base branch, into the branch")
    assert (
        "the side after `<<<<<<<` is the branch, and the side before `>>>>>>>` is main."
    ) in request
    assert "What the branch changed in those files:" in request
    assert "How the rebase changed" not in agent_runs.requests[1]
    assert "The files that conflicted, against main:" in agent_runs.requests[1]
    remote = git(origin, "rev-parse", BRANCH)
    git(origin, "merge-base", "--is-ancestor", pushed, remote)
    merges = git(origin, "log", "--merges", "--format=%P", f"main..{BRANCH}")
    assert merges.split() == [pushed, upstream]
    assert git(origin, "show", f"{BRANCH}:feature.py") == RESOLVED.strip()
    run = read_log(conflicted)["runs"][1]
    assert run["rebase"][0]["subject"] == f"Merge main into {BRANCH}"


def test_a_merge_whose_conflicts_stay_gives_up_and_pushes_nothing(
    conflicted: StoredPlan,
    agent_runs: FakeAgentRuns,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\nbranch_update = "merge"\n[apply]\nmax_rounds = 2\n')
    pushed = git(origin, "rev-parse", BRANCH)
    agent_runs.script = [lambda tools: "Tried.", lambda tools: "Tried again."]

    assert cli.main(["apply", str(conflicted)]) == 1

    assert (
        f"The conflicts of 'Merge main into {BRANCH}' with main are still "
        "unresolved in: feature.py."
    ) in capsys.readouterr().err
    assert git(origin, "rev-parse", BRANCH) == pushed
    clone = conflicted.parent / "repo"
    assert not (clone / ".git" / "MERGE_HEAD").exists()
    assert (clone / "feature.py").read_text() == "VALUE = 1\n"
    assert [step["resolved"] for step in read_log(conflicted)["runs"][1]["rebase"]] == [
        False,
        False,
    ]


def test_cancel_during_conflict_resolution_aborts_without_pushing(
    conflicted: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    before = git(origin, "rev-parse", BRANCH)

    def cancel(tools: dict[str, BaseTool]) -> str:
        writes("feature.py", RESOLVED)(tools)
        github.on_issue.append(
            Comment(101, "conversation", "maintainer", "OWNER", "/wonka cancel", "t")
        )
        return "Resolved."

    agent_runs.script = [cancel]
    assert cli.main(["apply", str(conflicted)]) == 0
    assert read_log(conflicted)["runs"][-1]["outcome"] == "cancelled"
    assert git(origin, "rev-parse", BRANCH) == before
    assert not (conflicted.parent / "repo" / ".git" / "rebase-merge").exists()
    assert not (conflicted.parent / "repo" / ".git" / "MERGE_HEAD").exists()


def writes_logged(name: str, content: str, report: str = "Moved it.") -> Step:
    """Write a file with a tool call the log records, as a real agent's is."""

    def step(tools: dict[str, BaseTool]) -> AIMessage:
        tools["write_file"].invoke({"path": name, "content": content})
        return AIMessage(
            report,
            tool_calls=[
                {"name": "write_file", "args": {"path": name}, "id": name},
            ],
        )

    return step


def test_writing_a_file_that_did_not_conflict_keeps_the_full_review(
    conflicted: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    def resolve(tools: dict[str, BaseTool]) -> str | AIMessage | None:
        writes("feature.py", RESOLVED)(tools)
        return writes_logged("other.py", "OTHER = 1\n")(tools)

    agent_runs.script = [resolve, verdict()]

    assert cli.main(["apply", str(conflicted)]) == 0

    history = json.loads(fenced(agent_runs.requests[1], "audit_log"))
    assert history["rounds"][-2]["round"] == "rebase"
    assert "<earlier_verdicts>" not in agent_runs.requests[1]


def test_writing_only_the_conflicted_file_keeps_the_narrow_review(
    conflicted: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [writes_logged("feature.py", RESOLVED), verdict()]

    assert cli.main(["apply", str(conflicted)]) == 0

    assert "<earlier_verdicts>" in agent_runs.requests[1]


def test_earlier_verdicts_with_an_unmet_one_keep_the_full_review(
    conflicted: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    log = read_log(conflicted)
    log["criteria"][0]["met"] = False
    write_log(conflicted.parent, log)
    agent_runs.script = [writes("feature.py", RESOLVED), verdict()]

    assert cli.main(["apply", str(conflicted)]) == 0

    assert "<audit_log>" in agent_runs.requests[1]
    assert "<earlier_verdicts>" not in agent_runs.requests[1]


def test_a_failed_narrow_review_goes_back_to_the_full_review(
    conflicted: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [
        writes("feature.py", RESOLVED),
        verdict(met=False),
        writes("feature.py", RESOLVED + "# fixed\n"),
        verdict(),
    ]

    assert cli.main(["apply", str(conflicted)]) == 0

    assert "<earlier_verdicts>" in agent_runs.requests[1]
    assert "<audit_log>" in agent_runs.requests[3]
    assert "<earlier_verdicts>" not in agent_runs.requests[3]


@pytest.fixture
def branch_deleted(
    plan: StoredPlan, agent_runs: FakeAgentRuns, push_to_origin: Callable[..., None]
) -> StoredPlan:
    """A published branch that deleted a file the default branch then changed."""

    def move(tools: dict[str, BaseTool]) -> str | AIMessage | None:
        tools["delete_file"].invoke({"path": "app.py"})
        return writes("usage.py", "unrelated = True\n")(tools)

    publish_first(plan, agent_runs, move)
    push_to_origin("app.py", "answer = 43\n")
    agent_runs.forget()
    return plan


@pytest.mark.parametrize("method", ["rebase", "merge"])
def test_a_file_the_branch_deleted_stays_deleted_though_the_agent_edits_nothing(
    branch_deleted: StoredPlan, agent_runs: FakeAgentRuns, origin: Path, method: str
) -> None:
    configure(f'[github]\nbranch_update = "{method}"\n')
    agent_runs.script = [lambda tools: "Nothing to carry over.", verdict()]

    assert cli.main(["apply", str(branch_deleted)]) == 0

    request = agent_runs.requests[0]
    assert "The branch deleted these files and main changed them" in request
    assert "main deleted these files" not in request
    assert "app.py" in fenced(request, "changed_files")
    assert fenced(request, "conflicts") == ""
    assert "app.py" not in git(origin, "ls-tree", "--name-only", BRANCH)
    assert read_log(branch_deleted)["runs"][1]["rebase"][0]["resolved"] is True


@pytest.mark.parametrize("method", ["rebase", "merge"])
def test_a_file_the_base_deleted_stays_deleted_and_the_change_moves(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    origin: Path,
    push_to_origin: Callable[..., None],
    method: str,
) -> None:
    publish_first(plan, agent_runs, writes("app.py", "answer = 1\n"))
    push_to_origin("app.py", None)
    push_to_origin("usage.py", "unrelated = True\n")
    agent_runs.forget()
    configure(f'[github]\nbranch_update = "{method}"\n')
    agent_runs.script = [writes_logged("usage.py", "answer = 1\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    request = agent_runs.requests[0]
    assert "main deleted these files and the branch changed them" in request
    assert "The branch deleted these files" not in request
    assert "app.py" not in git(origin, "ls-tree", "--name-only", BRANCH)
    assert git(origin, "show", f"{BRANCH}:usage.py") == "answer = 1"
    assert "<audit_log>" in agent_runs.requests[1]

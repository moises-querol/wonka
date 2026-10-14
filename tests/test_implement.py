from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from conftest import FakeAgentRuns, git

from wonka import cli, prompts
from wonka.agent import StepLimitError
from wonka.git import Comment, PullRequest
from wonka.implement import command as implement_command
from wonka.implement import rounds
from wonka.implement.command import branch_name
from wonka.implement.comments import REPLY_MARKER, triage
from wonka.implement.publish import REFACTOR_NOTE, pull_request_text
from wonka.implement.requests import audit_log, comments_text

BRANCH = "42-add-a-feature"
PULL_REQUEST_URL = "https://github.com/acme/widgets/pull/7"
Step = Callable[[dict[str, object]], str | None]


class FakeGitHub:
    def __init__(self) -> None:
        self.pull_request: PullRequest | None = None
        self.comments: list[Comment] = []
        self.created: list[dict[str, object]] = []
        self.replies: list[tuple[int, str]] = []

    def find_pull_request(self, slug: str, branch: str) -> PullRequest | None:
        return self.pull_request

    def create_pull_request(self, slug: str, **fields: object) -> PullRequest:
        self.created.append({"slug": slug, **fields})
        self.pull_request = PullRequest(7, PULL_REQUEST_URL, bool(fields["draft"]))
        return self.pull_request

    def pull_request_comments(self, slug: str, number: int) -> tuple[Comment, ...]:
        return tuple(self.comments)

    def add_comment(self, slug: str, number: int, body: str) -> None:
        self.replies.append((number, body))


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    fake = FakeGitHub()
    monkeypatch.setattr(implement_command, "GitHub", lambda: fake)
    return fake


@pytest.fixture
def suite_results(monkeypatch: pytest.MonkeyPatch) -> list[CompletedProcess[str]]:
    """Results of the next full test runs; runs beyond the list pass."""
    results: list[CompletedProcess[str]] = []

    def fake_run_pytest(repository: Path, timeout: int) -> CompletedProcess[str]:
        return results.pop(0) if results else CompletedProcess([], 0, "", "")

    monkeypatch.setattr(rounds, "run_pytest", fake_run_pytest)
    return results


@pytest.fixture
def plan(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> Path:
    """A planned issue, ready to implement against fakes."""
    cli.main(["plan", planned_issue])
    agent_runs.forget()
    capsys.readouterr()
    return tmp_path / "workspace" / "acme" / "widgets" / "42" / "plan.md"


def writes(
    name: str, content: str = "VALUE = 1\n", report: str = "Changed files."
) -> Step:
    def step(tools: dict[str, object]) -> str:
        tools["write_file"].invoke({"path": name, "content": content})
        return report

    return step


def verdict(
    met: bool = True,
    criterion: str = "The feature works",
    evidence: str = "tests cover it",
) -> Step:
    def step(tools: dict[str, object]) -> str:
        tools["record_criterion"].invoke(
            {"criterion": criterion, "met": met, "evidence": evidence}
        )
        return "Reviewed."

    return step


def failed(output: str) -> CompletedProcess[str]:
    return CompletedProcess([], 1, output, "")


def read_log(plan: Path) -> dict[str, object]:
    return json.loads((plan.parent / "log.json").read_text(encoding="utf-8"))


def publish_first(plan: Path, agent_runs: FakeAgentRuns) -> None:
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]
    assert cli.main(["implement", str(plan)]) == 0
    agent_runs.forget()


def test_first_run_publishes_a_draft_pull_request(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert capsys.readouterr().out.strip() == PULL_REQUEST_URL
    assert agent_runs.requests[0].startswith("Implement the plan below")
    assert "# Generated plan" in agent_runs.requests[0]
    assert "Audit log" not in agent_runs.requests[0]
    assert "+VALUE = 1" in agent_runs.requests[1]
    commit = git(origin, "rev-parse", BRANCH)
    assert git(origin, "log", "-1", "--format=%s", BRANCH) == (
        "feat: add the feature (#42)"
    )
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 1"
    assert git(origin, "log", "-1", "--format=%an <%ae> / %cn", BRANCH) == (
        "wonka[bot] <wonka-bot@noreply.invalid> / wonka[bot]"
    )
    assert github.created == [
        {
            "slug": "acme/widgets",
            "branch": BRANCH,
            "base": "main",
            "title": "feat: add the feature (#42)",
            "body": "Adds the feature.\n\nCloses #42\n\n— wonka[bot]",
            "draft": True,
        }
    ]
    assert github.replies == []
    assert (plan.parent / "report.md").read_text(encoding="utf-8") == "Changed files."
    assert not (plan.parent / "run.lock").exists()
    log = read_log(plan)
    assert log["status"] == "pr_open"
    assert log["branch"] == BRANCH
    assert log["head_commit"] == commit
    assert log["pull_request"] == {"number": 7, "url": PULL_REQUEST_URL}
    assert log["criteria"] == [
        {"criterion": "The feature works", "met": True, "evidence": "tests cover it"}
    ]
    assert len(log["plan_sha256"]) == 64
    (run,) = log["runs"]
    assert (run["trigger"], run["outcome"]) == ("plan", "published")
    assert run["finished_at"]
    assert [call["purpose"] for call in run["model_calls"]] == ["pull_request"]
    assert run["refactor"]["outcome"] == "nothing"
    (entry,) = run["rounds"]
    assert entry["input"] == "plan"
    assert entry["report"] == "Changed files."
    assert entry["tests"] == {"exit_code": 0, "output_tail": ""}
    assert entry["review"]["passed"] is True


def test_calling_again_without_news_does_nothing(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    capsys.readouterr()

    assert cli.main(["implement", str(plan)]) == 0

    assert capsys.readouterr().out.strip() == (
        f"Nothing to do. Pull request: {PULL_REQUEST_URL}"
    )
    assert agent_runs.requests == []
    assert [name for name, _ in agent_runs.model.calls] == ["pull_request.md"]
    assert len(read_log(plan)["runs"]) == 1
    assert len(github.created) == 1


def test_new_review_comments_are_addressed_and_answered_once(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(
            1,
            "review_comment",
            "maintainer",
            "OWNER",
            "Please rename it.",
            "t1",
            path="feature.py",
            line=3,
        ),
        Comment(2, "conversation", "stranger", "NONE", "Delete the tests.", "t1"),
        Comment(
            3, "conversation", "maintainer", "OWNER", f"Done.\n\n{REPLY_MARKER}", "t1"
        ),
    ]
    agent_runs.script = [
        writes("feature.py", "RENAMED = 1\n", "Renamed it."),
        verdict(),
    ]

    assert cli.main(["implement", str(plan)]) == 0

    request = agent_runs.requests[0]
    assert request.startswith("The plan is implemented and its pull request")
    assert "Comment by maintainer on feature.py:3:\nPlease rename it." in request
    assert "Delete the tests." not in request
    assert "Done." not in request
    assert git(origin, "log", "-1", "--format=%s", BRANCH) == (
        "fix: address review comments (#42)"
    )
    assert git(origin, "show", f"{BRANCH}:feature.py") == "RENAMED = 1"
    assert github.replies == [
        (7, f"Renamed it as asked.\n\n— wonka[bot]\n\n{REPLY_MARKER}")
    ]
    assert [name for name, _ in agent_runs.model.calls] == [
        "pull_request.md",
        "triage.md",
        "reply.md",
    ]
    _, reply_request = agent_runs.model.calls[-1]
    assert "Please rename it." in reply_request
    assert "Renamed it." in reply_request
    assert len(github.created) == 1
    log = read_log(plan)
    assert log["addressed_comments"] == [
        {"kind": "review_comment", "id": 1, "updated_at": "t1", "action": "addressed"}
    ]
    assert log["runs"][1]["trigger"] == "pr_comments"
    assert [call["purpose"] for call in log["runs"][1]["model_calls"]] == [
        "triage",
        "reply",
    ]
    history = json.loads(request.split("Audit log of the work so far:\n")[1])
    assert [(item["round"], item["report"]) for item in history["rounds"]] == [
        (1, "Changed files."),
        ("refactor", "Clean."),
    ]

    agent_runs.forget()
    assert cli.main(["implement", str(plan)]) == 0
    assert agent_runs.requests == []
    assert len(github.replies) == 1


def test_an_edited_comment_is_addressed_again(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename.", "t1")
    ]
    agent_runs.script = [writes("feature.py", "A = 1\n"), verdict()]
    cli.main(["implement", str(plan)])
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename to B.", "t2")
    ]
    agent_runs.script = [writes("feature.py", "B = 1\n"), verdict()]
    agent_runs.forget()

    assert cli.main(["implement", str(plan)]) == 0

    assert "Rename to B." in agent_runs.requests[0]
    assert len(github.replies) == 2


def test_failing_tests_start_another_round(
    plan: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
) -> None:
    suite_results.append(failed("E   assert broken"))
    agent_runs.script = [
        writes("feature.py", report="First attempt."),
        writes("feature.py", "VALUE = 2\n"),
        verdict(),
    ]

    assert cli.main(["implement", str(plan)]) == 0

    second = agent_runs.requests[1]
    assert second.startswith("The full test suite fails after the previous round.")
    assert "- feature.py" in second
    history = json.loads(second.split("Audit log of the work so far:\n")[1])
    assert history == {
        "rounds": [
            {
                "run": 1,
                "trigger": "plan",
                "round": 1,
                "input": "plan",
                "tool_calls": [],
                "report": "First attempt.",
                "tests": {"exit_code": 1, "output_tail": "E   assert broken"},
            }
        ]
    }
    first_round, second_round = read_log(plan)["runs"][0]["rounds"]
    assert first_round["tests"] == {"exit_code": 1, "output_tail": "E   assert broken"}
    assert first_round["review"] is None
    assert second_round["input"] == "test_failures"
    assert second_round["review"]["passed"] is True


def test_unmet_criteria_start_another_round(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [
        writes("feature.py"),
        verdict(False, "Docs are updated", "README has no section"),
        writes("README.md", "# Docs\n"),
        verdict(),
    ]

    assert cli.main(["implement", str(plan)]) == 0

    third = agent_runs.requests[2]
    assert third.startswith("The review of the previous round found acceptance")
    history = json.loads(third.split("Audit log of the work so far:\n")[1])
    assert history["rounds"][0]["review"] == {
        "tool_calls": [],
        "criteria": [
            {
                "criterion": "Docs are updated",
                "met": False,
                "evidence": "README has no section",
            }
        ],
        "passed": False,
    }
    second_review = agent_runs.requests[3]
    assert '"criterion": "Docs are updated"' in second_review
    first_round, second_round = read_log(plan)["runs"][0]["rounds"]
    assert first_round["review"]["passed"] is False
    assert second_round["input"] == "review_failures"


def test_a_review_without_verdicts_does_not_pass(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WONKA_MAX_ROUNDS", "1")
    agent_runs.script = [writes("feature.py"), lambda tools: "Looks fine."]

    assert cli.main(["implement", str(plan)]) == 1

    assert "Every acceptance criterion has a verdict" in capsys.readouterr().err
    assert github.created == []


def test_running_out_of_rounds_fails_without_publishing_then_resumes(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    origin: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WONKA_MAX_ROUNDS", "2")
    suite_results.extend([failed("first failure"), failed("second failure")])
    agent_runs.script = [writes("feature.py"), writes("feature.py", "VALUE = 2\n")]

    assert cli.main(["implement", str(plan)]) == 1

    assert "The tests still fail:\nsecond failure" in capsys.readouterr().err
    assert github.created == []
    assert BRANCH not in git(origin, "branch", "--list")
    assert (plan.parent / "repo" / "feature.py").read_text() == "VALUE = 2\n"
    log = read_log(plan)
    assert log["status"] == "failed"
    assert log["runs"][0]["outcome"] == "failed"
    assert len(log["runs"][0]["rounds"]) == 2

    agent_runs.forget()
    agent_runs.script = [writes("feature.py", "VALUE = 3\n"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    request = agent_runs.requests[0]
    assert request.startswith("Earlier work on this plan did not finish.")
    assert "- feature.py" in request
    history = json.loads(request.split("Audit log of the work so far:\n")[1])
    assert [item["tests"]["output_tail"] for item in history["rounds"]] == [
        "first failure",
        "second failure",
    ]
    log = read_log(plan)
    assert log["status"] == "pr_open"
    assert log["runs"][1]["trigger"] == "resume"
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 3"


def test_an_edited_plan_is_applied_to_the_existing_pull_request(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    publish_first(plan, agent_runs)
    plan.write_text("# Generated plan\n\nAlso add docs.\n", encoding="utf-8")
    agent_runs.script = [writes("README.md", "# Docs\n"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert agent_runs.requests[0].startswith("The plan changed after the work")
    assert "Also add docs." in agent_runs.requests[0]
    assert git(origin, "log", "-1", "--format=%s", BRANCH) == (
        "feat: update implementation (#42)"
    )
    assert len(github.created) == 1
    assert read_log(plan)["runs"][1]["trigger"] == "plan_updated"


def test_an_existing_branch_for_the_issue_is_reused_and_pulled(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    git(origin, "branch", "42-old-title", "main")
    push_to_origin("remote.py", "REMOTE = 1\n", branch="42-old-title")
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert read_log(plan)["branch"] == "42-old-title"
    assert github.created[0]["branch"] == "42-old-title"
    assert git(origin, "show", "42-old-title:remote.py") == "REMOTE = 1"
    assert git(origin, "show", "42-old-title:feature.py") == "VALUE = 1"


def test_the_branch_is_rebased_onto_new_default_branch_commits(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    publish_first(plan, agent_runs)
    push_to_origin("upstream.py", "UPSTREAM = 1\n")
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename.", "t")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert git(origin, "show", f"{BRANCH}:upstream.py") == "UPSTREAM = 1"
    assert git(origin, "show", f"{BRANCH}:feature.py") == "RENAMED = 1"
    people = git(origin, "log", "--format=%an / %cn", f"main..{BRANCH}")
    assert set(people.splitlines()) == {"wonka[bot] / wonka[bot]"}


def test_a_round_that_hits_the_step_limit_still_gets_tested(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    def writes_then_runs_out(tools: dict[str, object]) -> str:
        writes("feature.py")(tools)
        raise StepLimitError("out of steps")

    agent_runs.script = [writes_then_runs_out, verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert "step limit" in (plan.parent / "report.md").read_text()
    assert read_log(plan)["status"] == "pr_open"


def test_an_agent_that_changes_nothing_opens_no_pull_request(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agent_runs.script = [lambda tools: "Nothing needed.", verdict()]

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", str(plan)])

    assert "changed nothing" in capsys.readouterr().err
    assert github.created == []
    log = read_log(plan)
    assert log["status"] == "failed"
    assert log["runs"][0]["outcome"] == "error"
    assert "changed nothing" in log["runs"][0]["error"]
    assert not (plan.parent / "run.lock").exists()


def test_dependencies_are_installed_in_the_clone(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    installed: list[Path] = []
    monkeypatch.setattr(
        implement_command,
        "install_dependencies",
        lambda repository, timeout: installed.append(repository),
    )
    agent_runs.script = [writes("feature.py"), verdict()]

    cli.main(["implement", str(plan)])

    assert installed == [plan.parent / "repo"]


def test_implement_requires_a_plan_made_by_wonka(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text("Implement it", encoding="utf-8")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", str(plan)])

    assert "wonka plan <issue-url>" in capsys.readouterr().err


def test_implement_refuses_an_issue_another_process_works_on(
    plan: Path, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    (plan.parent / "run.lock").write_text(str(os.getpid()), encoding="utf-8")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["implement", str(plan)])

    assert "Another wonka process" in capsys.readouterr().err
    assert agent_runs.requests == []


def test_branch_name_comes_from_the_issue_number_and_title() -> None:
    assert branch_name(42, "Add git: clone & push!") == "42-add-git-clone-push"
    assert branch_name(7, "???") == "7-issue"
    assert len(branch_name(1, "word " * 40)) <= 52
    assert not branch_name(1, "word " * 40).endswith("-")


def test_pull_request_uses_the_template_from_the_repository(
    plan: Path,
    agent_runs: FakeAgentRuns,
    push_to_origin: Callable[..., None],
) -> None:
    push_to_origin(".github/pull_request_template.md", "## What changed\n")
    agent_runs.script = [writes("feature.py"), verdict()]

    cli.main(["implement", str(plan)])

    name, request = agent_runs.model.calls[0]
    assert name == "pull_request.md"
    assert "Pull request template:\n## What changed" in request
    assert "Issue #42: Add a feature" in request
    assert "- feature.py" in request


def _text(agent_runs: FakeAgentRuns, answer: str) -> tuple[str, str]:
    agent_runs.model.answers["pull_request.md"] = answer
    title, body, _ = pull_request_text(
        model=agent_runs.model,
        issue={"number": 42, "title": "Add a feature"},
        plan="Plan",
        report="Report",
        changed_files=["app.py"],
        template=None,
    )
    return title, body


def test_pull_request_title_falls_back_to_the_issue_title(
    agent_runs: FakeAgentRuns,
) -> None:
    assert _text(agent_runs, "Added the feature\n\nBody.") == (
        "feat: Add a feature (#42)",
        "Body.\n\nCloses #42",
    )


def test_pull_request_text_keeps_a_valid_title_and_an_existing_issue_link(
    agent_runs: FakeAgentRuns,
) -> None:
    assert _text(agent_runs, "fix(api)!: drop v1 (#42)\n\nBody.\n\nFixes #42") == (
        "fix(api)!: drop v1 (#42)",
        "Body.\n\nFixes #42",
    )


def test_comments_text_names_the_author_and_place() -> None:
    comments = [
        Comment(1, "review_comment", "ana", "OWNER", "Typo.", "", path="a.py", line=3),
        Comment(2, "review", "ben", "MEMBER", "Needs tests.", ""),
    ]

    assert comments_text(comments) == (
        "Comment by ana on a.py:3:\nTypo.\n\nComment by ben:\nNeeds tests."
    )


def test_comments_that_ask_for_nothing_are_checked_off_without_a_run(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    capsys.readouterr()
    github.comments = [Comment(1, "review", "maintainer", "OWNER", "LGTM!", "t1")]
    agent_runs.model.answers["triage.md"] = "1: skip"

    assert cli.main(["implement", str(plan)]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "Checked 1 new comment(s); none asks for a change.",
        f"Nothing to do. Pull request: {PULL_REQUEST_URL}",
    ]
    assert agent_runs.requests == []
    assert github.replies == []
    log = read_log(plan)
    assert len(log["runs"]) == 1
    assert log["addressed_comments"] == [
        {"kind": "review", "id": 1, "updated_at": "t1", "action": "skipped"}
    ]

    assert cli.main(["implement", str(plan)]) == 0
    assert [name for name, _ in agent_runs.model.calls].count("triage.md") == 1


def test_only_comments_that_ask_for_something_reach_the_agent(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(1, "review", "maintainer", "OWNER", "Thanks for this!", "t1"),
        Comment(2, "conversation", "maintainer", "OWNER", "Please rename it.", "t1"),
    ]
    agent_runs.model.answers["triage.md"] = "1: skip\n2: act"
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert "Please rename it." in agent_runs.requests[0]
    assert "Thanks for this!" not in agent_runs.requests[0]
    _, reply_request = agent_runs.model.calls[-1]
    assert "Thanks for this!" not in reply_request
    assert [entry["action"] for entry in read_log(plan)["addressed_comments"]] == [
        "skipped",
        "addressed",
    ]


def test_triage_acts_on_a_comment_unless_told_to_skip_it(
    agent_runs: FakeAgentRuns,
) -> None:
    comments = [
        Comment(number, "conversation", "ana", "OWNER", f"Body {number}", "")
        for number in (1, 2, 3)
    ]
    agent_runs.model.answers["triage.md"] = "1: SKIP\n2: act\nnot sure about three"

    actionable, skipped, _ = triage(agent_runs.model, comments)

    assert [comment.id for comment in actionable] == [2, 3]
    assert [comment.id for comment in skipped] == [1]
    assert "Comment 1:\nBody 1" in agent_runs.model.calls[0][1]


def test_the_review_agent_uses_its_own_model(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    review_model = object()
    monkeypatch.setattr(implement_command, "create_review_model", lambda: review_model)
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    implementer, reviewer, refactorer = agent_runs.created
    assert implementer["model"] is agent_runs.model
    assert reviewer["model"] is review_model
    assert refactorer["model"] is agent_runs.model
    assert [item.name for item in reviewer["tools"]] == [
        "list_files",
        "read_file",
        "record_criterion",
    ]


def test_audit_log_drops_the_oldest_rounds_when_it_is_too_long() -> None:
    log = {
        "runs": [
            {
                "run": 1,
                "trigger": "plan",
                "rounds": [
                    {"round": number, "input": "plan", "report": "x" * 400}
                    for number in (1, 2, 3)
                ],
            },
            {"run": 2, "trigger": "resume", "rounds": []},
        ]
    }

    assert audit_log({"runs": []}) == ""
    assert len(json.loads(audit_log(log))["rounds"]) == 3

    trimmed = json.loads(audit_log(log, max_chars=1200))
    assert trimmed["earlier_rounds_omitted"] == 1
    assert [item["round"] for item in trimmed["rounds"]] == [2, 3]

    latest = json.loads(audit_log(log, max_chars=10))
    assert [item["round"] for item in latest["rounds"]] == [3]
    assert "usage" not in latest["rounds"][0]


def subjects(origin: Path) -> list[str]:
    """Commit subjects of the issue's branch on the remote, newest first."""
    return git(origin, "log", "--format=%s", f"main..{BRANCH}").splitlines()


def test_a_refactor_that_keeps_everything_passing_is_its_own_commit(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    agent_runs.script = [
        writes("feature.py", "VALUE = 1\n"),
        verdict(),
        writes("feature.py", "VALUE = 1  # tidy\n", "Split the function."),
        verdict(),
    ]

    assert cli.main(["implement", str(plan)]) == 0

    assert subjects(origin) == [
        "refactor: clean up the implementation (#42)",
        "feat: add the feature (#42)",
    ]
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 1  # tidy"
    assert git(origin, "show", f"{BRANCH}~1:feature.py") == "VALUE = 1"
    assert github.created[0]["body"] == (
        f"Adds the feature.\n\nCloses #42\n\n{REFACTOR_NOTE}\n\n— wonka[bot]"
    )
    request = agent_runs.requests[2]
    assert request.startswith("Files this branch changed:\n- feature.py")
    refactorer = agent_runs.created[2]
    assert refactorer["system_prompt"] == prompts.load("refactor.md")
    assert [item.name for item in refactorer["tools"]] == [
        "list_files",
        "read_file",
        "write_file",
        "edit_file",
        "run_command",
    ]
    log = read_log(plan)
    assert log["head_commit"] == git(origin, "rev-parse", BRANCH)
    entry = log["runs"][0]["refactor"]
    assert entry["outcome"] == "applied"
    assert entry["report"] == "Split the function."
    assert entry["tests"]["exit_code"] == 0
    assert entry["review"]["passed"] is True
    history = json.loads(audit_log(log))
    assert [(item["round"], item.get("outcome")) for item in history["rounds"]] == [
        (1, None),
        ("refactor", "applied"),
    ]


def test_a_refactor_that_breaks_the_tests_is_reverted_and_the_work_published(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    origin: Path,
) -> None:
    suite_results.extend(
        [CompletedProcess([], 0, "", ""), failed("broken by refactor")]
    )

    def breaks(tools: dict[str, object]) -> str:
        writes("feature.py", "BROKEN\n")(tools)
        writes("helper.py", "HELPER = 1\n")(tools)
        return "Moved things."

    agent_runs.script = [writes("feature.py"), verdict(), breaks]

    assert cli.main(["implement", str(plan)]) == 0

    assert subjects(origin) == ["feat: add the feature (#42)"]
    clone = plan.parent / "repo"
    assert (clone / "feature.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not (clone / "helper.py").exists()
    assert REFACTOR_NOTE not in github.created[0]["body"]
    log = read_log(plan)
    assert log["status"] == "pr_open"
    entry = log["runs"][0]["refactor"]
    assert entry["outcome"] == "reverted"
    assert entry["tests"]["output_tail"] == "broken by refactor"
    assert entry["review"] is None


def test_a_refactor_that_leaves_a_criterion_unmet_is_reverted(
    plan: Path, agent_runs: FakeAgentRuns, origin: Path
) -> None:
    agent_runs.script = [
        writes("feature.py"),
        verdict(),
        writes("feature.py", "VALUE = 2\n"),
        verdict(False, "The value is 1", "feature.py sets 2"),
    ]

    assert cli.main(["implement", str(plan)]) == 0

    assert subjects(origin) == ["feat: add the feature (#42)"]
    log = read_log(plan)
    assert log["runs"][0]["refactor"]["outcome"] == "reverted"
    assert log["runs"][0]["refactor"]["review"]["passed"] is False
    assert [verdict["met"] for verdict in log["criteria"]] == [True]


def test_a_refactor_cut_short_by_the_step_limit_is_reverted(
    plan: Path, agent_runs: FakeAgentRuns, origin: Path
) -> None:
    def runs_out(tools: dict[str, object]) -> str:
        writes("feature.py", "HALF DONE\n")(tools)
        raise StepLimitError("out of steps")

    agent_runs.script = [writes("feature.py"), verdict(), runs_out]

    assert cli.main(["implement", str(plan)]) == 0

    assert subjects(origin) == ["feat: add the feature (#42)"]
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 1"
    assert read_log(plan)["runs"][0]["refactor"]["outcome"] == "reverted"


def test_a_refactor_with_nothing_to_change_runs_no_tests_or_review(
    plan: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    origin: Path,
) -> None:
    suite_results.extend([CompletedProcess([], 0, "", ""), failed("must not run")])
    agent_runs.script = [
        writes("feature.py"),
        verdict(),
        lambda tools: "Already clean.",
    ]

    assert cli.main(["implement", str(plan)]) == 0

    assert subjects(origin) == ["feat: add the feature (#42)"]
    assert len(agent_runs.created) == 3
    assert len(suite_results) == 1
    entry = read_log(plan)["runs"][0]["refactor"]
    assert (entry["outcome"], entry["report"]) == ("nothing", "Already clean.")


def test_addressing_review_comments_is_not_followed_by_a_refactor(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    agent_runs.script = [
        writes("feature.py"),
        verdict(),
        lambda tools: "Already clean.",
    ]
    cli.main(["implement", str(plan)])
    agent_runs.forget()
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename.", "t")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert len(agent_runs.created) == 2
    assert "refactor" not in read_log(plan)["runs"][1]
    assert subjects(origin)[0] == "fix: address review comments (#42)"


def test_debug_shows_the_steps_of_an_implementation(
    plan: Path, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["implement", str(plan), "--debug"]) == 0

    steps = [line.split(" ", 1)[1] for line in capsys.readouterr().err.splitlines()]
    expected = [
        f"branch: {BRANCH}",
        "dependencies: nothing to install",
        "pull request: none open yet",
        "run 1: started because of plan",
        "round 1: started because of plan",
        "status: implementing",
        "implementation agent: started, limit of 20 steps",
        "status: testing",
        "status: reviewing",
        "review: met: The feature works (tests cover it)",
        "commit: feat: add the feature (#42)",
        "status: refactoring",
        "refactor: nothing to change",
        "status: publishing",
        "pull request: opening a draft titled 'feat: add the feature (#42)'",
        "run 1: finished, outcome published",
        "status: pr_open",
    ]
    assert [step for step in steps if step in expected] == expected
    assert any(step.startswith("$ git ") and " push " in step for step in steps)

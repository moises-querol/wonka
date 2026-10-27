from __future__ import annotations

import hashlib
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import (
    PULL_REQUEST_URL,
    FakeAgentRuns,
    FakeGitHub,
    Step,
    configure,
    failed,
    git,
    read_log,
    verdict,
    writes,
)
from langchain_core.tools import BaseTool

from wonka import cli
from wonka.bot import REPLY_MARKER
from wonka.git import Comment, IssueReference, LabelledIssue

ISSUE = IssueReference("acme", "widgets", 42)
PLAN = "# Plan\n\n## Acceptance criteria\n\n- The feature works\n"


@pytest.fixture
def labelled(
    planned_issue: str,
    github: FakeGitHub,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    tmp_path: Path,
) -> Path:
    """Issue 42 carries the label and its plan is `PLAN`; return the plan's path."""
    github.labelled = [LabelledIssue(ISSUE)]
    agent_runs.script = [lambda tools: PLAN]
    return tmp_path / "workspace" / "acme" / "widgets" / "42" / "plan.md"


def command(
    identifier: int,
    body: str,
    association: str = "OWNER",
    kind: str = "conversation",
    author: str = "maintainer",
    updated_at: str = "2000-01-01T00:00:00Z",
) -> Comment:
    return Comment(identifier, kind, author, association, body, updated_at)


def implements(agent_runs: FakeAgentRuns) -> None:
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]


def work() -> int:
    return cli.main(["work", "acme/widgets"])


def notices(github: FakeGitHub) -> list[str]:
    return [
        body
        for _, body in github.posted.values()
        if "<!-- wonka:status -->" not in body
    ]


def test_a_new_plan_waits_for_approval_in_the_status_comment(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert work() == 0

    assert github.created == []
    assert f"Waiting for `/wonka apply` on the plan {labelled}." in (
        capsys.readouterr().out
    )
    log = read_log(labelled)
    status = github.status()
    assert github.posted[log["status_comment_id"]][0] == 42
    assert status.startswith("<!-- wonka:status -->\n\n### Wonka: Waiting for approval")
    assert "**Next:** `/wonka apply` to implement this plan" in status
    assert "<details><summary>Plan</summary>\n\n# Plan" in status
    assert "- ⬜ The feature works" in status
    assert status.endswith(REPLY_MARKER)
    (notice,) = notices(github)
    assert "Comment `/wonka apply` to have it implemented" in notice

    assert work() == 0

    assert len(github.posted) == 2
    assert [identifier for identifier, _ in github.edits] == [log["status_comment_id"]]


def test_an_approved_plan_is_implemented_until_it_changes(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work()
    github.on_issue = [command(101, "/wonka apply")]
    implements(agent_runs)

    assert work() == 0

    assert len(github.created) == 1
    log = read_log(labelled)
    assert log["approved_plan_sha256"] == hashlib.sha256(PLAN.encode()).hexdigest()
    assert log["commands"] == [
        {"kind": "conversation", "id": 101, "command": "apply", "outcome": "done"}
    ]
    assert github.reactions == [(101, "eyes"), (101, "+1")]
    status = github.status()
    assert f"**Pull request:** {PULL_REQUEST_URL}" in status
    assert "- ✅ The feature works" in status
    assert "### Wonka: `pr_open`" in status

    labelled.write_text(PLAN + "- It is fast\n", encoding="utf-8")
    agent_runs.forget()
    capsys.readouterr()
    assert work() == 0

    assert agent_runs.requests == []
    assert "Waiting for `/wonka apply`" in capsys.readouterr().out
    assert github.reactions == [(101, "eyes"), (101, "+1")]


def test_planning_again_takes_the_guidance_and_clears_the_approval(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    work()
    github.on_issue = [
        command(101, "/wonka apply"),
        command(102, "/wonka plan Use the cache.\nAnd keep it small."),
    ]
    agent_runs.forget()
    agent_runs.script = [lambda tools: "# New plan\n"]

    assert work() == 0

    (request,) = agent_runs.requests
    assert (
        "Guidance for this plan, from a person who may approve it:\n"
        '<comment author="maintainer">\nUse the cache.\nAnd keep it small.\n'
        "</comment>"
    ) in request
    assert "/wonka" not in request
    assert labelled.read_text(encoding="utf-8") == "# New plan\n"
    log = read_log(labelled)
    assert "approved_plan_sha256" not in log
    assert [entry["command"] for entry in log["commands"]] == ["apply", "plan"]
    assert github.created == []


def cancels_while_working(github: FakeGitHub, association: str = "OWNER") -> Step:
    """Write the round's file, then have a person cancel while the run works."""

    def step(tools: dict[str, BaseTool]) -> str:
        writes("feature.py")(tools)
        github.on_issue.append(command(102, "/wonka cancel", association))
        return "Changed files."

    return step


@pytest.mark.parametrize("met", [False, True])
def test_cancel_ends_a_running_step_and_holds_the_issue_until_apply(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    met: bool,
) -> None:
    configure("[github]\nrequire_approval = false\n")
    agent_runs.script = [
        lambda tools: PLAN,
        cancels_while_working(github),
        verdict(met=met),
    ]

    assert work() == 0

    assert github.created == []
    assert len(agent_runs.requests) == 3
    log = read_log(labelled)
    assert log["runs"][-1]["outcome"] == "cancelled"
    assert log["cancelled"] is True
    assert (
        git(labelled.parent / "repo", "rev-list", "--count", "origin/main..HEAD") == "0"
    )
    assert github.reactions == [(102, "eyes"), (102, "+1")]
    assert "### Wonka: Cancelled by `/wonka cancel`" in github.status()
    assert "nothing more was committed or pushed" in capsys.readouterr().out

    agent_runs.forget()
    assert work() == 0

    assert agent_runs.requests == []
    assert "Cancelled by `/wonka cancel`;" in capsys.readouterr().out
    github.on_issue.append(command(103, "/wonka apply"))
    implements(agent_runs)

    assert work() == 0

    assert len(github.created) == 1
    log = read_log(labelled)
    assert (log["cancelled"], log["runs"][-1]["outcome"]) == (False, "published")


@pytest.mark.parametrize("association", ["CONTRIBUTOR", "NONE"])
def test_a_running_step_ignores_a_cancel_from_an_untrusted_role(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, association: str
) -> None:
    configure("[github]\nrequire_approval = false\n")
    agent_runs.script = [
        lambda tools: PLAN,
        cancels_while_working(github, association),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert work() == 0

    assert len(github.created) == 1
    assert "cancelled" not in read_log(labelled)


def test_cancel_between_steps_holds_the_issue_until_it_is_planned_again(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work()
    github.on_issue = [command(101, "/wonka apply"), command(102, "/wonka cancel")]
    agent_runs.forget()
    capsys.readouterr()

    assert work() == 0

    assert agent_runs.requests == []
    assert read_log(labelled)["cancelled"] is True
    assert "Cancelled by `/wonka cancel`;" in capsys.readouterr().out
    github.on_issue.append(command(103, "/wonka plan Keep it small."))
    agent_runs.script = [lambda tools: PLAN]

    assert work() == 0

    log = read_log(labelled)
    assert log["cancelled"] is False
    assert "### Wonka: Waiting for approval" in github.status()


def test_apply_retries_an_issue_whose_rounds_ran_out(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[github]\nrequire_approval = false\n[implement]\nmax_rounds = 1\n")
    agent_runs.script = [lambda tools: PLAN, writes("feature.py")]
    suite_results.append(failed("FAILED test_feature - still broken"))

    assert work() == 1

    status = github.status()
    assert "### Wonka: Stopped after a run that did not finish" in status
    assert "<details><summary>Last failure</summary>" in status
    assert "still broken" in status
    assert any("last run did not finish" in notice for notice in notices(github))
    capsys.readouterr()
    assert work() == 0
    assert "The last run failed" in capsys.readouterr().out
    github.on_issue = [command(101, "/wonka apply")]
    implements(agent_runs)

    assert work() == 0

    assert len(github.created) == 1
    assert read_log(labelled)["runs"][-1]["outcome"] == "published"


@pytest.mark.parametrize(
    ("body", "reaction", "reply"),
    [
        ("/wonka help", "+1", "| `/wonka apply` |"),
        ("/wonka frobnicate", "confused", "Unknown command `/wonka frobnicate`."),
    ],
)
def test_help_and_unknown_commands_reply_with_the_commands(
    labelled: Path,
    github: FakeGitHub,
    body: str,
    reaction: str,
    reply: str,
) -> None:
    github.on_issue = [command(101, body)]

    assert work() == 0

    assert github.reactions == [(101, "eyes"), (101, reaction)]
    (answer,) = [text for text in notices(github) if "| Command | Effect |" in text]
    assert reply in answer
    assert answer.endswith(REPLY_MARKER)


def test_only_people_with_a_trusted_role_command_and_each_command_counts_once(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\ntrusted_logins = ["rabbit[bot]"]\n')
    github.on_issue = [
        command(101, "/wonka apply", "CONTRIBUTOR"),
        command(102, "/wonka apply", "NONE", author="rabbit[bot]"),
        command(103, f"/wonka apply\n{REPLY_MARKER}"),
        command(104, "/wonka help", "MEMBER"),
    ]

    work()
    work()

    assert github.reactions == [(104, "eyes"), (104, "+1")]
    assert [entry["id"] for entry in read_log(labelled)["commands"]] == [104]
    assert "approved_plan_sha256" not in read_log(labelled)


@pytest.fixture
def in_review(labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub) -> Path:
    """Issue 42's plan is approved and its pull request open."""
    work()
    github.on_issue = [command(101, "/wonka apply")]
    implements(agent_runs)
    work()
    agent_runs.forget()
    github.reactions.clear()
    return labelled


def test_commands_in_the_pull_requests_conversation_count_too(
    in_review: Path, github: FakeGitHub
) -> None:
    github.on_pull_request = [command(201, "/wonka help")]

    assert work() == 0

    assert github.reactions == [(201, "eyes"), (201, "+1")]
    assert [entry["id"] for entry in read_log(in_review)["commands"]][-1] == 201


def test_a_command_on_a_file_or_in_a_review_gets_one_pointer_to_the_conversation(
    in_review: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.on_pull_request = [
        command(5, "/wonka apply", kind="review_comment"),
        command(6, "/wonka apply", kind="review"),
    ]

    work()
    work()

    pointers = [
        (number, body)
        for number, body in github.posted.values()
        if "Commands go in the pull request's conversation" in body
    ]
    assert [number for number, _ in pointers] == [7, 7]
    assert github.reactions == []
    log = read_log(in_review)
    assert [(entry["kind"], entry["outcome"]) for entry in log["commands"][1:]] == [
        ("review_comment", "refused"),
        ("review", "refused"),
    ]
    assert agent_runs.model.calls[-1][0] != "triage.md"


def test_commands_never_reach_triage_from_implement(
    in_review: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.comments = [
        command(301, "/wonka help"),
        command(7, "/wonka apply", kind="review_comment"),
    ]
    calls = len(agent_runs.model.calls)

    assert cli.main(["apply", str(in_review)]) == 0

    assert agent_runs.model.calls[calls:] == []
    assert read_log(in_review)["addressed_comments"] == []
    assert github.reactions == []


def test_cancel_on_a_pull_request_records_the_hold_and_can_resume(
    in_review: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    in_review.write_text(PLAN + "\n", encoding="utf-8")
    github.on_issue.append(command(102, "/wonka apply"))

    def cancel(tools: dict[str, BaseTool]) -> str:
        writes("another.py")(tools)
        github.on_pull_request.append(command(201, "/wonka cancel"))
        return "Changed files."

    agent_runs.script = [cancel, verdict(met=False)]
    assert work() == 0
    log = read_log(in_review)
    assert log["runs"][-1]["outcome"] == "cancelled"
    assert log["cancelled"] is True
    assert github.reactions[-2:] == [(201, "eyes"), (201, "+1")]
    assert log["commands"][-1] == {
        "kind": "conversation",
        "id": 201,
        "command": "cancel",
        "outcome": "done",
    }
    agent_runs.forget()
    assert work() == 0
    assert agent_runs.requests == []
    github.on_pull_request.append(command(202, "/wonka apply"))
    agent_runs.script = [writes("another.py"), verdict()]
    assert work() == 0
    assert read_log(in_review)["cancelled"] is False
    assert read_log(in_review)["runs"][-1]["outcome"] == "published"


def test_apply_lifts_a_cancel_before_the_first_plan(
    labelled: Path, github: FakeGitHub
) -> None:
    github.on_issue = [command(101, "/wonka cancel")]
    assert work() == 0
    assert not labelled.exists()
    github.on_issue.append(command(102, "/wonka apply"))
    assert work() == 0
    assert read_log(labelled)["cancelled"] is False
    assert labelled.exists()


def test_cancel_during_refactor_does_not_commit_or_push_the_refactor(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure("[github]\nrequire_approval = false\n")

    def cancel(tools: dict[str, BaseTool]) -> str:
        writes("cleanup.py")(tools)
        github.on_issue.append(command(102, "/wonka cancel"))
        return "Cleaned up."

    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        cancel,
        verdict(),
    ]
    assert work() == 0
    log = read_log(labelled)
    assert log["runs"][-1]["outcome"] == "cancelled"
    assert log["cancelled"] is True
    assert github.created == []
    assert (
        git(labelled.parent / "repo", "rev-list", "--count", "origin/main..HEAD") == "1"
    )
    assert (labelled.parent / "repo" / "cleanup.py").exists()

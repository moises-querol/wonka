from __future__ import annotations

import hashlib
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import (
    PULL_REQUEST_URL,
    FakeAgentRuns,
    FakeGitHub,
    configure,
    failed,
    read_log,
    verdict,
    writes,
)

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
) -> Comment:
    return Comment(identifier, kind, author, association, body, "t")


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


def test_a_stopped_issue_is_skipped_until_it_is_applied(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work()
    github.on_issue = [command(101, "/wonka stop")]
    capsys.readouterr()

    assert work() == 0
    assert work() == 0

    assert capsys.readouterr().out.count("Stopped by `/wonka stop`") == 2
    assert "### Wonka: Stopped by `/wonka stop`" in github.status()
    github.on_issue.append(command(102, "/wonka apply"))
    implements(agent_runs)

    assert work() == 0

    assert len(github.created) == 1
    assert read_log(labelled)["stopped"] is False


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
        ("/wonka help", "+1", "| `/wonka stop` |"),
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
        command(101, "/wonka stop", "CONTRIBUTOR"),
        command(102, "/wonka stop", "NONE", author="rabbit[bot]"),
        command(103, f"/wonka stop\n{REPLY_MARKER}"),
        command(104, "/wonka help", "MEMBER"),
    ]

    work()
    work()

    assert github.reactions == [(104, "eyes"), (104, "+1")]
    assert [entry["id"] for entry in read_log(labelled)["commands"]] == [104]
    assert "stopped" not in read_log(labelled)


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
    github.on_pull_request = [command(201, "/wonka stop")]

    assert work() == 0

    assert github.reactions == [(201, "eyes"), (201, "+1")]
    assert read_log(in_review)["stopped"] is True


def test_a_command_on_a_file_or_in_a_review_gets_one_pointer_to_the_conversation(
    in_review: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.on_pull_request = [
        command(5, "/wonka stop", kind="review_comment"),
        command(6, "/wonka stop", kind="review"),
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
    assert not log["stopped"]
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

    assert cli.main(["implement", str(in_review)]) == 0

    assert agent_runs.model.calls[calls:] == []
    assert read_log(in_review)["addressed_comments"] == []
    assert github.reactions == []

from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub
from helpers import FakeAgentRuns, StoredPlan, configure, read_log, verdict, writes

from wonka import cli
from wonka.bot import REPLY_MARKER
from wonka.git import Comment, GitError, IssueReference, LabelledIssue

ISSUE = IssueReference("acme", "widgets", 42)
PLAN = (
    "# Plan\n\n## Steps\n1. Add it.\n\n## Acceptance criteria\n\n- The feature works\n"
)


@pytest.fixture
def labelled(
    planned_issue: str,
    github: FakeGitHub,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    tmp_path: Path,
) -> StoredPlan:
    """Issue 42 carries the label; its first `work` plans `PLAN` and implements
    it. Return the plan's path."""
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[42] = {"wonka"}
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]
    return StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")


def comment(
    identifier: int,
    body: str,
    association: str = "OWNER",
    kind: str = "conversation",
    author: str = "maintainer",
) -> Comment:
    return Comment(identifier, kind, author, association, body, "2000-01-01T00:00:00Z")


def work() -> int:
    return cli.main(["work", "acme/widgets"])


def test_every_trusted_command_gets_one_thumbs_up(
    labelled: StoredPlan, github: FakeGitHub
) -> None:
    github.on_issue = [
        comment(101, "/wonka help"),
        comment(102, "/wonka frobnicate"),
        comment(103, "/wonka apply", "CONTRIBUTOR"),
    ]

    work()
    work()

    assert github.reactions == [
        ("conversation", 101, "+1"),
        ("conversation", 102, "+1"),
    ]


def test_a_misplaced_command_gets_a_thumbs_up_too(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    work()
    agent_runs.forget()
    github.on_pull_request = [comment(5, "/wonka apply", kind="review_comment")]

    work()

    assert github.reactions == [("review_comment", 5, "+1")]


def test_a_failed_reaction_does_not_stop_the_command(
    labelled: StoredPlan, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    github.write_failures["reaction"] = GitError("gh failed: HTTP 403")
    github.on_issue = [comment(101, "/wonka help")]

    assert work() == 0

    (entry,) = read_log(labelled)["commands"]
    assert (entry["id"], entry["outcome"]) == (101, "done")
    assert any("| Command | Effect |" in body for _, body in github.replies)
    assert "WARNING acme/widgets#42 Could not react" in capsys.readouterr().out


def test_a_trusted_comment_mentioning_wonka_gets_one_thumbs_up(
    labelled: StoredPlan, github: FakeGitHub
) -> None:
    configure('[github]\ntrusted_logins = ["rabbit[bot]"]\n')
    github.on_issue = [
        comment(101, "Thanks @wonka, looks right"),
        comment(102, "@wonka look", "NONE", author="stranger"),
        comment(103, "@wonkatron look"),
        comment(104, f"@wonka replied\n{REPLY_MARKER}"),
        comment(105, "@wonka here too", "NONE", author="rabbit[bot]"),
    ]

    work()
    work()

    assert github.reactions == [
        ("conversation", 101, "+1"),
        ("conversation", 105, "+1"),
    ]
    assert read_log(labelled)["reacted_mentions"] == [
        {"kind": "conversation", "id": 101},
        {"kind": "conversation", "id": 105},
    ]


def test_a_command_mentioning_wonka_gets_one_thumbs_up(
    labelled: StoredPlan, github: FakeGitHub
) -> None:
    github.on_issue = [comment(101, "/wonka help @wonka")]

    work()

    assert github.reactions == [("conversation", 101, "+1")]


def test_mentions_on_the_pull_request_are_reacted_to_once(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    work()
    agent_runs.forget()
    github.on_pull_request = [
        comment(201, "@wonka see here"),
        comment(202, "@wonka this line", kind="review_comment"),
    ]

    work()
    work()

    assert github.reactions == [
        ("conversation", 201, "+1"),
        ("review_comment", 202, "+1"),
    ]

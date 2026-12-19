"""What a pass prints again of what an earlier pass already said."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import (
    FakeAgentRuns,
    StoredPlan,
    configure,
    printed,
    spend,
    verdict,
    writes,
)

from wonka import cli
from wonka.git import GitError, IssueReference, LabelledIssue
from wonka.store import open_store

ISSUE = IssueReference("acme", "widgets", 42)
OTHER = IssueReference("acme", "widgets", 43)
BLOCKER = IssueReference("acme", "widgets", 7)
SECOND_BLOCKER = IssueReference("acme", "widgets", 8)
ONE_UNCHANGED = (
    "Messages unchanged since an earlier pass: 1. `wonka status` shows every issue."
)


def _pass(capsys: pytest.CaptureFixture[str], *options: str) -> list[str]:
    """The lines one pass of `work` prints on stdout."""
    cli.main(["work", "acme/widgets", *options])
    return printed(capsys.readouterr().out)


@pytest.fixture
def blocked(github: FakeGitHub) -> FakeGitHub:
    """One labelled issue that waits for another."""
    github.labelled = [LabelledIssue(ISSUE, total_blocked_by=1)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    github.blocking_issues[ISSUE.number] = [BLOCKER]
    return github


def test_a_message_is_printed_again_only_once_it_changes(
    blocked: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _pass(capsys) == [f"Issue {ISSUE.url}", "Issue is blocked by: #7"]
    assert _pass(capsys) == [ONE_UNCHANGED]

    blocked.blocking_issues[ISSUE.number] = [SECOND_BLOCKER]

    assert _pass(capsys) == [f"Issue {ISSUE.url}", "Issue is blocked by: #8"]


def test_messages_are_left_out_with_several_workers_too(
    blocked: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _pass(capsys, "--workers", "2")

    assert first == [
        f"acme/widgets#42: Issue {ISSUE.url}",
        "acme/widgets#42: Issue is blocked by: #7",
    ]
    assert _pass(capsys, "--workers", "2") == [ONE_UNCHANGED]


def test_a_terminal_shows_every_message(
    blocked: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _pass(capsys)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    assert _pass(capsys) == first


def test_an_error_is_printed_on_every_pass_with_its_issue(
    blocked: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    blocked.blocking_error = GitError("no answer")

    for _ in range(2):
        assert cli.main(["work", "acme/widgets"]) == 1
        output = capsys.readouterr()
        assert printed(output.out) == [f"Issue {ISSUE.url}"]
        assert "no answer" in output.err


def test_a_step_that_works_shows_its_issue_before_its_first_log_line(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["work", "acme/widgets"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == f"Issue {ISSUE.url}"
    assert any("status: " in line for line in lines[1:])


def test_a_repository_at_its_daily_budget_gets_one_line_for_all_its_issues(
    github: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(OTHER)]
    today = datetime.now(UTC).date()
    spend(open_store(tmp_path / "workspace"), "acme/widgets", today, 100)

    (line,) = _pass(capsys)

    assert line.startswith("Waiting: issues changing acme/widgets spent 100 tokens")
    assert _pass(capsys) == [ONE_UNCHANGED]

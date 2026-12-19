"""What a pass prints again of what an earlier pass already said."""

from __future__ import annotations

import sys
from datetime import UTC, datetime, tzinfo
from pathlib import Path
from typing import Any

import pytest
from fake_github import FakeGitHub
from helpers import (
    FakeAgentRuns,
    StoredPlan,
    configure,
    spend,
    stamped,
    verdict,
    writes,
)

from wonka import bot, cli, output
from wonka.git import GitError, IssueReference, LabelledIssue
from wonka.settings import workspace_store
from wonka.store import open_store
from wonka.work import command as work_command

ISSUE = IssueReference("acme", "widgets", 42)
OTHER = IssueReference("acme", "widgets", 43)
BLOCKER = IssueReference("acme", "widgets", 7)
SECOND_BLOCKER = IssueReference("acme", "widgets", 8)
ONE_UNCHANGED = (
    "DEBUG Messages unchanged since an earlier pass: 1. "
    "`wonka status` shows every issue."
)
STEP = "acme/widgets#42"


def _pass(capsys: pytest.CaptureFixture[str], *options: str) -> list[str]:
    """The lines one pass of `work` logs on stdout, without their time."""
    cli.main(["work", "acme/widgets", *options])
    return stamped(capsys.readouterr().out)


def _refused() -> None:
    raise GitError("HTTP 502")


def _says(monkeypatch: pytest.MonkeyPatch, *messages: str) -> None:
    """Make the step of every issue print the messages and do nothing else."""

    def work_on(github: FakeGitHub, reference: IssueReference) -> int:
        for message in messages:
            print(message)
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)


@pytest.fixture
def blocked(github: FakeGitHub) -> FakeGitHub:
    """One labelled issue that waits for another."""
    github.labelled = [LabelledIssue(ISSUE, total_blocked_by=1)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    github.blocking_issues[ISSUE.number] = [BLOCKER]
    return github


@pytest.fixture
def labelled_issue(github: FakeGitHub) -> FakeGitHub:
    """One labelled issue that waits for nothing."""
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    return github


def test_a_message_is_printed_again_only_once_it_changes(
    blocked: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _pass(capsys) == [f"INFO {STEP} Issue is blocked by: #7"]
    assert _pass(capsys) == []

    blocked.blocking_issues[ISSUE.number] = [SECOND_BLOCKER]

    assert _pass(capsys) == [f"INFO {STEP} Issue is blocked by: #8"]


def test_debug_counts_the_messages_left_out(
    blocked: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert ONE_UNCHANGED not in _pass(capsys, "--debug")

    again = _pass(capsys, "--debug")

    assert again[-1] == ONE_UNCHANGED
    assert f"INFO {STEP} Issue is blocked by: #7" not in again


def test_the_digest_ignores_the_time(
    blocked: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Later(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)

    _pass(capsys)
    monkeypatch.setattr(output, "datetime", Later)

    assert _pass(capsys) == []

    blocked.blocking_issues[ISSUE.number] = [SECOND_BLOCKER]
    cli.main(["work", "acme/widgets"])
    time = datetime.fromisoformat(capsys.readouterr().out.split()[0])
    assert time == Later.now()
    assert time.utcoffset() is not None


def test_only_the_new_one_of_several_messages_is_printed(
    labelled_issue: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _says(monkeypatch, "Marked it ready.", "Waiting for review.")
    assert _pass(capsys) == [
        f"INFO {STEP} Marked it ready.",
        f"INFO {STEP} Waiting for review.",
    ]

    _says(monkeypatch, "Waiting for review.")
    assert _pass(capsys) == []

    _says(monkeypatch, "Checked 1 new comment.", "Waiting for review.")
    assert _pass(capsys) == [f"INFO {STEP} Checked 1 new comment."]


def test_the_other_lines_of_a_message_are_indented(
    labelled_issue: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _says(monkeypatch, "Split into:\n- first\n- second", "Waiting.")

    assert _pass(capsys) == [
        f"INFO {STEP} Split into:",
        "  - first",
        "  - second",
        f"INFO {STEP} Waiting.",
    ]


def test_a_warning_is_logged_once_with_its_level(
    labelled_issue: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def work_on(github: FakeGitHub, reference: IssueReference) -> int:
        work_command.logger.warning("The image has no %s.", "version")
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert _pass(capsys) == [f"WARNING {STEP} The image has no version."]
    assert _pass(capsys) == []


def test_a_problem_the_step_carries_on_from_is_a_warning_logged_once(
    labelled_issue: FakeGitHub, capsys: pytest.CaptureFixture[str], monkeypatch: Any
) -> None:
    def work_on(github: FakeGitHub, reference: IssueReference) -> int:
        bot.post("post a notice", _refused)
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert _pass(capsys) == [f"WARNING {STEP} Could not post a notice: HTTP 502"]
    assert _pass(capsys) == []


def test_a_container_that_cannot_be_removed_is_logged_once(
    blocked: FakeGitHub, capsys: pytest.CaptureFixture[str], monkeypatch: Any
) -> None:
    monkeypatch.setattr(
        work_command.sandbox,
        "remove_leftover_containers",
        lambda: output.print_warning("Could not remove the container abc"),
    )

    assert "WARNING Could not remove the container abc" in _pass(capsys)
    assert _pass(capsys) == []


def test_messages_are_left_out_with_several_workers_too(
    blocked: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    blocked.labelled.append(LabelledIssue(OTHER, total_blocked_by=1))
    blocked.blocking_issues[OTHER.number] = [SECOND_BLOCKER]

    assert sorted(_pass(capsys, "--workers", "2")) == [
        "INFO acme/widgets#42 Issue is blocked by: #7",
        "INFO acme/widgets#43 Issue is blocked by: #8",
    ]
    assert _pass(capsys, "--workers", "2") == []


@pytest.mark.parametrize(
    ("options", "prefix"), [((), ""), (("--workers", "2"), f"{STEP}: ")]
)
def test_a_terminal_shows_every_message_without_a_header(
    options: tuple[str, ...],
    prefix: str,
    blocked: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    shown = [f"{prefix}Issue {ISSUE.url}", f"{prefix}Issue is blocked by: #7"]

    assert _pass(capsys, *options) == shown
    assert _pass(capsys, *options) == shown

    blocked.blocking_error = GitError("no answer")
    cli.main(["work", "acme/widgets", *options])
    assert capsys.readouterr().err == "no answer\n"


def test_an_error_is_logged_on_every_pass_and_its_end_is_news(
    blocked: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _pass(capsys) == [f"INFO {STEP} Issue is blocked by: #7"]
    blocked.blocking_error = GitError("no answer\ntry later")

    for _ in range(2):
        assert cli.main(["work", "acme/widgets"]) == 1
        output = capsys.readouterr()
        assert output.out == ""
        assert stamped(output.err) == [f"ERROR {STEP} no answer", "  try later"]

    blocked.blocking_error = None
    assert _pass(capsys) == [f"INFO {STEP} Issue is blocked by: #7"]


def test_a_failure_that_stops_the_pass_is_logged_as_an_error(
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuses() -> None:
        raise GitError("no login")

    monkeypatch.setattr(work_command, "github_account", refuses)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["work", "acme/widgets"])

    assert stamped(capsys.readouterr().err) == ["ERROR no login"]
    assert workspace_store().last_pass() is None


def test_a_step_that_works_logs_its_progress_with_its_issue(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    lines = _pass(capsys)

    assert f"INFO {STEP} Started running the tests" in lines
    assert all(line.startswith(f"INFO {STEP} ") for line in lines)


def test_a_pass_without_issues_says_so_once_and_still_counts_as_finished(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    github.labelled = []
    none = "INFO acme/widgets No open issues labelled 'wonka' in acme/widgets."

    assert _pass(capsys) == [none]
    workspace_store().record_pass(datetime(2026, 1, 1, tzinfo=UTC))
    assert _pass(capsys) == []

    assert str(workspace_store().last_pass()) > "2026-01-01T00:00:00+00:00"

    github.labelled = [LabelledIssue(ISSUE)]
    _pass(capsys)
    github.labelled = []
    assert _pass(capsys) == [none]


def test_a_pass_with_a_failed_issue_finishes_without_touching_the_issue(
    plan: StoredPlan, blocked: FakeGitHub
) -> None:
    before = workspace_store().log(ISSUE)
    blocked.blocking_error = GitError("no answer")

    assert cli.main(["work", "acme/widgets"]) == 1

    assert workspace_store().last_pass() is not None
    assert workspace_store().log(ISSUE) == before


def test_a_repository_at_its_daily_budget_gets_one_line_for_all_its_issues(
    github: FakeGitHub, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(OTHER)]
    today = datetime.now(UTC).date()
    spend(open_store(tmp_path / "workspace"), "acme/widgets", today, 100)

    (line,) = _pass(capsys)

    assert line.startswith(
        "INFO acme/widgets Waiting: issues changing acme/widgets spent 100 tokens"
    )
    assert _pass(capsys) == []

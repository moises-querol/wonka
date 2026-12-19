"""`record_ending`: how an issue's pull request ended, recorded once."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from fake_github import FakeGitHub
from helpers import issue_at, read_log, stored_history, write_log

from wonka.apply.ending import record_ending
from wonka.git import GitError, GitHub, PullRequestFile
from wonka.store import HistoryRow
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import LOG_VERSION

UPDATED = "2026-01-01T12:00:00+00:00"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """Issue 42 with its pull request 7 open, and tokens spent on it."""
    folder = tmp_path / "workspace" / "acme" / "widgets" / "42"
    (folder / "repo").mkdir(parents=True)
    write_log(
        folder,
        {
            "version": LOG_VERSION,
            "repository": "acme/widgets",
            "status": "pr_open",
            "updated_at": UPDATED,
            "pull_request": {"number": 7, "url": "https://example/pr"},
            "planning": [
                {"model": "anthropic:opus", "usage": {"opus": {"input_tokens": 9}}}
            ],
        },
    )
    return folder


def _record(github: FakeGitHub, folder: Path, *, progress: bool = True) -> object:
    workspace = issue_at(folder)
    log = IssueLog(workspace, cast(Any, workspace.read_log()), progress=progress)
    return record_ending(cast(GitHub, github), workspace, log)


def _history(folder: Path) -> list[HistoryRow]:
    return stored_history(issue_at(folder).store, "acme")


def _count_writes(
    workspace: IssueWorkspace, monkeypatch: pytest.MonkeyPatch
) -> list[int]:
    writes: list[int] = []
    add = workspace.store.add_history

    def counted(rows: Any) -> None:
        writes.append(len(rows))
        add(rows)

    monkeypatch.setattr(
        type(workspace.store), "add_history", lambda _, rows: counted(rows)
    )
    return writes


def test_a_merge_is_recorded_with_its_history_and_the_issue_closed(
    folder: Path, github: FakeGitHub
) -> None:
    github.pull_request_states[7] = "merged"
    github.pull_request_file_list = (PullRequestFile("a.py", "added", 1, 0),)

    assert _record(github, folder) == "merged"
    assert _record(github, folder) == "merged"

    log = read_log(folder)
    assert log["status"] == "merged"
    assert log["merged"]["changed"] == ["a.py"]
    assert log["issue_closed"] is True
    assert github.closed_issue_numbers == [42]
    assert [(row.model, row.tokens, row.outcome) for row in _history(folder)] == [
        ("anthropic:opus", 9, "merged")
    ]
    # A recorded merge is not read again.
    assert github.state_lookups == [("acme/widgets", 7)]
    assert github.file_lookups == [("acme/widgets", 7)]


def test_a_close_is_recorded_once_and_read_again_for_a_reopen(
    folder: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes = _count_writes(issue_at(folder), monkeypatch)
    github.pull_request_states[7] = "closed"

    assert _record(github, folder) == "closed"
    assert _record(github, folder) == "closed"

    assert read_log(folder)["status"] == "closed"
    assert writes == [1]
    assert [row.outcome for row in _history(folder)] == ["closed"]
    assert github.closed_issue_numbers == []

    github.pull_request_states[7] = "open"

    assert _record(github, folder) == "open"
    assert read_log(folder)["status"] == "pr_open"
    assert github.state_lookups == [("acme/widgets", 7)] * 3


def test_an_open_pull_request_changes_nothing(folder: Path, github: FakeGitHub) -> None:
    before = read_log(folder)

    assert _record(github, folder) == "open"

    assert read_log(folder) == before
    assert _history(folder) == []


def test_an_ending_noticed_without_progress_keeps_the_last_update(
    folder: Path, github: FakeGitHub
) -> None:
    github.pull_request_states[7] = "closed"

    assert _record(github, folder, progress=False) == "closed"

    assert read_log(folder)["updated_at"] == UPDATED


def test_a_merge_is_not_recorded_until_its_lessons_are_learned(
    folder: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    github.pull_request_states[7] = "merged"
    learned: list[bool] = []

    def learn(workspace: object, log: object) -> bool:
        learned.append(True)
        return len(learned) > 1

    monkeypatch.setattr("wonka.clean.retention.learn_merged", learn)

    assert _record(github, folder) is None
    assert read_log(folder)["status"] == "pr_open"
    assert _history(folder) == []

    assert _record(github, folder) == "merged"
    assert len(_history(folder)) == 1


def test_a_history_that_cannot_be_read_keeps_the_ending(
    folder: Path,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    github.pull_request_states[7] = "closed"

    def fail(*_: object) -> object:
        raise GitError("HTTP 502")

    monkeypatch.setattr(github, "reviews", fail)

    assert _record(github, folder) == "closed"

    assert read_log(folder)["status"] == "closed"
    assert _history(folder) == []
    assert (
        "Could not record the history of issue "
        "https://github.com/acme/widgets/issues/42: HTTP 502"
    ) in caplog.text


def test_a_log_without_a_pull_request_is_refused_by_its_issue(
    folder: Path, github: FakeGitHub
) -> None:
    log = read_log(folder)
    del log["pull_request"]
    write_log(folder, log)

    with pytest.raises(ValueError, match="widgets/issues/42 records no pull request"):
        _record(github, folder)


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_a_history_that_failed_is_written_by_a_later_call(
    folder: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    github.pull_request_states[7] = state
    reviews = github.reviews

    def fail(*_: object) -> object:
        raise GitError("HTTP 502")

    monkeypatch.setattr(github, "reviews", fail)
    assert _record(github, folder) == state
    assert _history(folder) == []

    monkeypatch.setattr(github, "reviews", reviews)
    writes = _count_writes(issue_at(folder), monkeypatch)

    assert _record(github, folder) == state
    assert _record(github, folder) == state

    assert [row.outcome for row in _history(folder)] == [state]
    assert writes == [1]


def test_a_reopened_pull_request_writes_its_history_again_when_it_ends(
    folder: Path, github: FakeGitHub
) -> None:
    github.pull_request_states[7] = "closed"
    assert _record(github, folder) == "closed"
    github.pull_request_states[7] = "open"
    assert _record(github, folder) == "open"
    github.pull_request_states[7] = "merged"

    assert _record(github, folder) == "merged"

    assert [row.outcome for row in _history(folder)] == ["merged"]

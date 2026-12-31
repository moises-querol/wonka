"""Which issues `clean` and the cache clean-up read: never every one stored."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import configure, write_log

from wonka import cli
from wonka.clean import retention
from wonka.git import DEFAULT_HOST, IssueReference
from wonka.sandbox.caches import CACHE_DIRECTORIES
from wonka.store.sqlite import SQLiteStore

LONG_AGO = "2020-01-01T00:00:00+00:00"
PULL_REQUEST = {"number": 7, "url": "https://example/pr"}


def _issue(
    tmp_path: Path, number: int, status: str, updated_at: str, folder: bool = False
) -> None:
    path = tmp_path / "workspace" / "acme" / "widgets" / str(number)
    write_log(
        path,
        {
            "repository": "acme/widgets",
            "status": status,
            "pull_request": PULL_REQUEST,
            "updated_at": updated_at,
        },
    )
    if folder:
        (path / "repo").mkdir(parents=True)


def _spied(monkeypatch: pytest.MonkeyPatch, name: str) -> list[int]:
    """The numbers of the issues the store's method `name` is called with."""
    numbers: list[int] = []
    real = getattr(SQLiteStore, name)

    def spy(self: SQLiteStore, issue: IssueReference) -> object:
        numbers.append(issue.number)
        return real(self, issue)

    monkeypatch.setattr(SQLiteStore, name, spy)
    return numbers


def test_clean_reads_no_log_of_a_finished_issue_kept_by_its_limits(
    tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure("[retention]\nclone_days = 10\nrecord_days = 20\n")
    recent = datetime.now(UTC).isoformat()
    _issue(tmp_path, 1, "pr_open", recent)
    _issue(tmp_path, 2, "merged", LONG_AGO)
    _issue(tmp_path, 3, "closed", recent, folder=True)
    _issue(tmp_path, 4, "closed", recent)
    github.pull_request_states[7] = "open"
    monkeypatch.setattr(retention, "now", lambda: datetime.now(UTC) + timedelta(5))
    read = _spied(monkeypatch, "log")

    assert cli.main(["clean"]) == 0

    # The open pull request is checked, the old records go; the clone of #3
    # is not due for five more days.
    assert set(read) == {1, 2}
    assert (tmp_path / "workspace" / "acme" / "widgets" / "3" / "repo").exists()


def test_clean_reads_the_log_of_a_finished_issue_whose_clone_is_due(
    tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure("[retention]\nrecord_days = 20\n")
    recent = datetime.now(UTC).isoformat()
    _issue(tmp_path, 3, "closed", recent, folder=True)
    _issue(tmp_path, 4, "closed", recent)
    read = _spied(monkeypatch, "log")

    assert cli.main(["clean"]) == 0

    assert set(read) == {3}
    assert not (tmp_path / "workspace" / "acme" / "widgets" / "3").exists()


def test_the_caches_go_after_checking_the_locks_of_unfinished_issues_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "workspace" / "acme" / "widgets"
    for number, status in ((1, "merged"), (2, "closed"), (3, "pr_open")):
        _issue(tmp_path, number, status, LONG_AGO)
    caches = [folder / name for name in CACHE_DIRECTORIES]
    for cache in caches:
        cache.mkdir(parents=True)
    checked = _spied(monkeypatch, "held")
    store = SQLiteStore(tmp_path / "workspace" / "wonka.db")

    assert retention.drop_caches(folder, store, DEFAULT_HOST) == caches

    assert checked == [3]

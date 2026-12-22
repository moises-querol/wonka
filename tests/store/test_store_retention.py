"""The store operations a retention pass forgets old state with."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from wonka.git import IssueReference
from wonka.store import Lesson, Store, schema
from wonka.store.sqlite import SQLiteStore

SLUG = "acme/widgets"
OTHER_SLUG = "acme/gadgets"
ISSUE = IssueReference("acme", "widgets", 42)
CHILD = IssueReference("acme", "widgets", 43)
LATER = timedelta(minutes=1)


def _now() -> datetime:
    return datetime.now(UTC)


def _learned(text: str, source: IssueReference = ISSUE) -> Lesson:
    return Lesson(text, "learned", source)


def _archive_one(store: Store, slug: str) -> None:
    """Leave the repository one active lesson and one archived lesson."""
    lessons = [_learned("- Always a."), _learned("- Always b.")]
    store.add_lessons(slug, "implement", lambda _: lessons)
    store.compile_lessons(slug, "implement", lessons, lessons[:1], ["- Always ab."])


def test_an_issue_is_unfinished_until_its_log_is_merged_or_closed(
    store: Store,
) -> None:
    assert store.finished_at(ISSUE) is None
    store.save_log(ISSUE, {"status": "pr_open"})
    assert store.finished_at(ISSUE) is None

    before = _now().replace(microsecond=0)
    store.save_log(ISSUE, {"status": "merged"})
    finished = store.finished_at(ISSUE)

    assert finished is not None
    assert before <= finished <= _now()


def test_an_issue_keeps_when_it_finished_until_it_reopens(store: Store) -> None:
    store.save_log(ISSUE, {"status": "closed"})
    finished = store.finished_at(ISSUE)

    store.save_log(ISSUE, {"status": "closed", "notice": "saved again"})
    assert store.finished_at(ISSUE) == finished

    store.save_log(ISSUE, {"status": "pr_open"})
    assert store.finished_at(ISSUE) is None


def test_lesson_repositories_lists_each_repository_with_a_lesson(
    store: Store,
) -> None:
    assert store.lesson_repositories() == []
    store.save_log(IssueReference("acme", "other", 1), {"status": "new"})
    _archive_one(store, SLUG)
    store.add_archived_lessons(OTHER_SLUG, "review", lambda _: [_learned("- Never c.")])

    assert store.lesson_repositories() == [OTHER_SLUG, SLUG]


def test_forgetting_a_repository_s_lessons_keeps_the_other_repositories(
    store: Store,
) -> None:
    _archive_one(store, SLUG)
    store.add_lessons(SLUG, "review", lambda _: [Lesson("- Never x.", "person")])
    _archive_one(store, OTHER_SLUG)

    assert store.forget_lessons(SLUG) == 4

    assert store.lessons(SLUG, "implement") == []
    assert store.archived_lessons(SLUG, "implement") == []
    assert store.lessons(SLUG, "review") == []
    assert store.lesson_repositories() == [OTHER_SLUG]
    assert len(store.lessons(OTHER_SLUG, "implement")) == 2


def test_forgetting_lessons_keeps_their_source_issue_s_log(store: Store) -> None:
    log = {"status": "merged", "updated_at": "2026-01-01T00:00:00+00:00"}
    store.save_log(ISSUE, log)
    _archive_one(store, SLUG)

    store.forget_lessons(SLUG)

    assert store.log(ISSUE) == {**log, "runs": []}
    assert store.issues() == [(SLUG, 42)]


def test_forgetting_archived_lessons_keeps_the_newer_and_the_active_ones(
    store: Store,
) -> None:
    _archive_one(store, SLUG)
    _archive_one(store, OTHER_SLUG)

    assert store.forget_archived_lessons(_now() - LATER) == 0
    assert len(store.archived_lessons(SLUG, "implement")) == 1

    assert store.forget_archived_lessons(_now() + LATER) == 2

    assert store.archived_lessons(SLUG, "implement") == []
    assert store.archived_lessons(OTHER_SLUG, "implement") == []
    assert [lesson.text for lesson in store.lessons(SLUG, "implement")] == [
        "- Always ab.",
        "- Always b.",
    ]


def _issue_rows(store: SQLiteStore) -> int:
    with closing(sqlite3.connect(store.path)) as connection:
        (count,) = connection.execute("SELECT COUNT(*) FROM issues").fetchone()
    return int(count)


def test_forgetting_lessons_drops_the_issues_only_they_kept(tmp_path: Path) -> None:
    """A forgotten issue a lesson named, and its parent, go with the lesson;
    a sub-issue with a log keeps its parent."""
    store = SQLiteStore(tmp_path / "wonka.db")
    store.save_log(ISSUE, {"status": "new"})
    store.save_log(CHILD, {"status": "new"})
    store.set_parent(CHILD, ISSUE)
    store.add_lessons(SLUG, "implement", lambda _: [_learned("- Always a.", CHILD)])
    store.forget(ISSUE)
    assert _issue_rows(store) == 2

    store.forget_lessons(SLUG)

    assert _issue_rows(store) == 0


def test_forgetting_lessons_keeps_an_issue_another_lesson_names(
    tmp_path: Path,
) -> None:
    store = SQLiteStore(tmp_path / "wonka.db")
    _archive_one(store, SLUG)
    store.add_lessons(OTHER_SLUG, "review", lambda _: [_learned("- Never c.")])

    store.forget_lessons(SLUG)

    assert _issue_rows(store) == 1
    assert store.lessons(OTHER_SLUG, "review")[0].source == ISSUE


def _backup(store: SQLiteStore, revision: str, age: timedelta) -> Path:
    backup = schema.backup_path(store.path, revision)
    backup.write_bytes(b"copy")
    written = (_now() - age).timestamp()
    os.utime(backup, (written, written))
    return backup


def test_forgetting_backups_deletes_those_older_than_the_date(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "wonka.db")
    store.save_log(ISSUE, {"status": "new"})
    old = _backup(store, "0001", timedelta(days=40))
    wal = old.with_name(old.name + "-wal")
    wal.write_bytes(b"wal")
    new = _backup(store, "0002", timedelta(days=1))

    assert store.forget_backups(_now() - timedelta(days=30)) == [str(old)]

    assert not old.exists()
    assert not wal.exists()
    assert new.exists()
    assert store.path.exists()


def test_forgetting_every_backup_keeps_the_database(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "wonka.db")
    log = {"status": "new", "updated_at": "2026-01-01T00:00:00+00:00"}
    store.save_log(ISSUE, log)
    backups = [_backup(store, revision, LATER) for revision in ("0001", "0002")]

    assert store.forget_backups() == [str(backup) for backup in backups]

    assert store.forget_backups() == []
    assert store.log(ISSUE) == {**log, "runs": []}

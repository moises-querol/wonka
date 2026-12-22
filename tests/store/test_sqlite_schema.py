"""The rules the SQLite schema itself keeps, read and broken through SQL."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from wonka.git import GitHubHost, IssueReference
from wonka.lessons import Lessons
from wonka.store import Lesson, Outage, UsageRow, sqlite_base
from wonka.store.sqlite import SQLiteStore

SLUG = "acme/widgets"
ISSUE = IssueReference("acme", "widgets", 42)
CHILD = IssueReference("acme", "widgets", 43)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SQLiteStore:
    """A store whose clock ticks one second at every reading."""
    times = iter(f"2026-01-01T00:00:{second:02d}+00:00" for second in range(60))
    monkeypatch.setattr(sqlite_base, "now", lambda: next(times))
    return SQLiteStore(tmp_path / "wonka.db")


@pytest.fixture
def database(store: SQLiteStore) -> Iterator[sqlite3.Connection]:
    """A connection to the store's database, as another tool would open one."""
    store.save_baseline(SLUG, "abc")
    with closing(sqlite3.connect(store.path, isolation_level=None)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        yield connection


def _issue(database: sqlite3.Connection, number: int) -> dict[str, object] | None:
    database.row_factory = sqlite3.Row
    try:
        row = database.execute(
            "SELECT * FROM issues WHERE number = ?", (number,)
        ).fetchone()
    finally:
        database.row_factory = None
    return None if row is None else dict(row)


def test_repositories_are_keyed_by_the_store_host_owner_and_name(
    tmp_path: Path,
) -> None:
    store = SQLiteStore(tmp_path / "wonka.db", GitHubHost("https://github.example.com"))
    store.save_plan(ISSUE, "plan")

    with closing(sqlite3.connect(store.path)) as connection:
        rows = connection.execute(
            "SELECT host, owner, name FROM repositories"
        ).fetchall()
    assert rows == [("github.example.com", "acme", "widgets")]
    assert SQLiteStore(store.path).issues() == []


def test_a_log_s_fields_are_columns(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    store.save_log(
        ISSUE,
        {
            "issue": {"title": "Fix it"},
            "status": "pr_open",
            "branch": "wonka/42",
            "pull_request": {"number": 7},
        },
    )

    row = _issue(database, 42)
    assert row is not None
    assert (row["title"], row["status"], row["branch"], row["pull_request"]) == (
        "Fix it",
        "pr_open",
        "wonka/42",
        7,
    )


def test_the_plan_column_holds_its_sections_as_json(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    plan = "Here is the plan.\n## Summary\nAdd sign-in.\n## Steps\n1. Add it.\n"
    store.save_plan(ISSUE, plan)

    rows = database.execute(
        "SELECT json_extract(plan, '$.version'), json_extract(plan, '$.preamble'), "
        "json_extract(section.value, '$.title'), json_extract(section.value, '$.body') "
        "FROM issues, json_each(issues.plan, '$.sections') AS section "
        "WHERE number = 42 ORDER BY section.key"
    ).fetchall()
    assert rows == [
        (1, "Here is the plan.\n", "Summary", "Add sign-in.\n"),
        (1, "Here is the plan.\n", "Steps", "1. Add it.\n"),
    ]
    assert store.plan(ISSUE) == plan


def test_an_issue_records_when_it_started_changed_and_finished(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    store.save_log(ISSUE, {"status": "new"})
    store.save_plan(ISSUE, "plan")
    started = _issue(database, 42)
    store.save_log(ISSUE, {"status": "merged"})
    finished = _issue(database, 42)
    store.save_log(ISSUE, {"status": "closed"})
    still = _issue(database, 42)
    store.save_log(ISSUE, {"status": "pr_open"})
    reopened = _issue(database, 42)

    assert started is not None
    assert finished is not None
    assert still is not None
    assert reopened is not None
    assert started["created_at"] == finished["created_at"] == reopened["created_at"]
    assert started["updated_at"] != started["created_at"]
    assert started["finished_at"] is None
    assert finished["finished_at"] == finished["updated_at"]
    assert still["finished_at"] == finished["finished_at"]
    assert reopened["finished_at"] is None


def test_an_issue_changed_when_its_log_says_and_finished_when_first_saved_so(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    store.save_log(ISSUE, {"status": "pr_open", "updated_at": "2020-01-01T00:00:00"})
    open_row = _issue(database, 42)
    store.save_log(ISSUE, {"status": "merged", "updated_at": "2020-01-02T00:00:00"})
    merged = _issue(database, 42)

    assert open_row is not None
    assert merged is not None
    assert open_row["updated_at"] == "2020-01-01T00:00:00"
    assert merged["updated_at"] == "2020-01-02T00:00:00"
    assert str(merged["finished_at"]) > "2020-01-02T00:00:00"


def test_a_marker_row_starts_over_at_its_first_text(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    store.set_parent(CHILD, ISSUE)
    marker = _issue(database, 43)
    store.save_log(CHILD, {"status": "new"})
    started = _issue(database, 43)

    assert marker is not None
    assert started is not None
    assert (marker["status"], marker["plan"]) == (None, None)
    assert started["created_at"] != marker["created_at"]


def test_deleting_a_parent_deletes_its_sub_issues(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    store.save_log(ISSUE, {"status": "new"})
    store.save_log(CHILD, {"status": "new"})
    store.set_parent(CHILD, ISSUE)

    database.execute("DELETE FROM issues WHERE number = 42")

    assert _issue(database, 43) is None


def test_a_lesson_source_cannot_be_deleted(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    store.add_lessons(
        SLUG, "implement", lambda _: [Lesson("- Always a.", "learned", ISSUE)]
    )

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        database.execute("DELETE FROM issues WHERE number = 42")


def test_a_referenced_sub_issue_and_its_parent_stay_as_markers(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    store.save_log(ISSUE, {"status": "closed"})
    store.save_plan(CHILD, "plan")
    store.set_parent(CHILD, ISSUE)
    store.add_lessons(
        SLUG, "implement", lambda _: [Lesson("- Always a.", "learned", CHILD)]
    )

    store.forget(ISSUE)

    parent, child = _issue(database, 42), _issue(database, 43)
    assert parent is not None
    assert child is not None
    assert (parent["status"], parent["plan"], child["status"], child["plan"]) == (
        None,
    ) * 4
    assert child["parent_id"] == parent["id"]


def test_forgetting_removes_unreferenced_rows(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    store.save_log(ISSUE, {"status": "new"})
    store.set_parent(CHILD, ISSUE)

    store.forget(ISSUE)

    assert database.execute("SELECT COUNT(*) FROM issues").fetchone() == (0,)


@pytest.mark.parametrize(
    ("origin", "source"), [("learned", None), ("person", 1), ("compiled", 1)]
)
def test_only_a_learned_lesson_has_a_source_row(
    store: SQLiteStore, database: sqlite3.Connection, origin: str, source: int | None
) -> None:
    store.save_log(ISSUE, {"status": "new"})
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        database.execute(
            "INSERT INTO lessons (repository_id, kind, origin, position, lesson, "
            "source_issue_id, created_at, updated_at) "
            "VALUES (1, 'implement', ?, 1, '- Always a.', ?, 'now', 'now')",
            (origin, source),
        )


@pytest.mark.parametrize(
    ("column", "value"),
    [("kind", "planning"), ("status", "gone"), ("origin", "machine")],
)
def test_lesson_columns_take_only_known_values(
    database: sqlite3.Connection, column: str, value: str
) -> None:
    values = {
        "kind": "implement",
        "status": "active",
        "origin": "person",
        column: value,
    }
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        database.execute(
            "INSERT INTO lessons (repository_id, kind, status, origin, position, "
            "lesson, created_at, updated_at) "
            "VALUES (1, ?, ?, ?, 1, '- Always a.', 'now', 'now')",
            (values["kind"], values["status"], values["origin"]),
        )


def test_disabled_lessons_are_neither_followed_nor_compiled(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    lessons = [Lesson(f"- Always {n}.", "learned", ISSUE) for n in range(3)]
    store.add_lessons(SLUG, "implement", lambda _: lessons)
    database.execute(
        "UPDATE lessons SET status = 'disabled' WHERE lesson = '- Always 1.'"
    )

    assert store.lessons(SLUG, "implement") == [lessons[0], lessons[2]]
    assert store.archived_lessons(SLUG, "implement") == []
    assert Lessons(store, SLUG).read("implement") == [
        "- Always 0. (#42)",
        "- Always 2. (#42)",
    ]


def test_usage_never_holds_a_negative_count(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    store.save_usage(ISSUE, SLUG, [UsageRow("2026-01-01T00", "plan", "m", "")])
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        database.execute("UPDATE usage SET input = -1")


def test_an_outage_has_a_known_reason(
    store: SQLiteStore, database: sqlite3.Connection
) -> None:
    store.record_outage(
        Outage("openai:gpt", "2026-01-01T00:00:00+00:00", "unavailable")
    )

    assert database.execute("SELECT model, reason FROM outages").fetchall() == [
        ("openai:gpt", "unavailable")
    ]
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        database.execute(
            "INSERT INTO outages (model, reason, since) VALUES ('x', 'tired', 'now')"
        )

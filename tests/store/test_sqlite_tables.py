"""The schema declared in `tables.py` is the one the revisions build."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import create_engine

from wonka.git import IssueReference
from wonka.store import tables
from wonka.store.sqlite import SQLiteStore

Schema = Callable[[Path], dict[str, object]]


def test_autogenerate_finds_no_difference_from_the_head(
    tmp_path: Path, database_at: Callable[[Path, str], None]
) -> None:
    """What `alembic check` checks: a new revision would have nothing to do."""
    path = tmp_path / "wonka.db"
    database_at(path, "head")

    database = create_engine(f"sqlite:///{path}")
    try:
        with database.connect() as connection:
            context = MigrationContext.configure(
                connection,
                opts={"compare_type": True, "compare_server_default": True},
            )
            assert compare_metadata(context, tables.metadata) == []
    finally:
        database.dispose()


def test_the_head_is_exactly_what_the_declared_tables_create(
    tmp_path: Path, database_at: Callable[[Path, str], None], schema_of: Schema
) -> None:
    """Also what autogenerate misses: CHECKs, generated columns, partial indexes."""
    upgraded, created = tmp_path / "upgraded.db", tmp_path / "created.db"
    database_at(upgraded, "head")
    database = create_engine(f"sqlite:///{created}")
    try:
        tables.metadata.create_all(database)
    finally:
        database.dispose()

    assert schema_of(upgraded) == schema_of(created)


def test_an_integer_primary_key_is_the_rowid(
    tmp_path: Path, database_at: Callable[[Path, str], None]
) -> None:
    """So ids are SQLite's own row ids, as `INTEGER PRIMARY KEY` makes them."""
    path = tmp_path / "wonka.db"
    database_at(path, "head")

    with closing(sqlite3.connect(path)) as connection:
        plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT * FROM repositories WHERE id = 1"
        ).fetchall()
    assert "USING INTEGER PRIMARY KEY" in " ".join(str(row[3]) for row in plan)


def test_the_lessons_of_a_source_issue_are_found_by_index(
    tmp_path: Path, database_at: Callable[[Path, str], None]
) -> None:
    """As `forget` and the foreign key check of deleting an issue look them up."""
    path = tmp_path / "wonka.db"
    database_at(path, "head")

    with closing(sqlite3.connect(path)) as connection:
        plan = connection.execute(
            "EXPLAIN QUERY PLAN DELETE FROM issues WHERE id = ? "
            "AND NOT EXISTS (SELECT 1 FROM lessons "
            "WHERE lessons.source_issue_id = issues.id)",
            (1,),
        ).fetchall()
    details = [str(row[3]) for row in plan]
    assert any("lessons_by_source" in detail for detail in details), details
    assert not any(detail.startswith("SCAN lessons") for detail in details), details


def test_no_index_covers_a_column_computed_as_it_is_read(
    tmp_path: Path, database_at: Callable[[Path, str], None]
) -> None:
    """Each would parse the whole log on every save; stored ones parse it once."""
    path = tmp_path / "wonka.db"
    database_at(path, "head")

    with closing(sqlite3.connect(path)) as connection:
        indexed = {
            str(row[2])
            for (index,) in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' "
                "AND tbl_name = 'issues'"
            ).fetchall()
            for row in connection.execute(f"PRAGMA index_info({index})")
        }
        # `hidden` is 2 for a column computed as it is read, 3 for a stored one.
        kept = {
            str(row[1]): int(row[6])
            for row in connection.execute("PRAGMA table_xinfo(issues)")
        }
    read = {name for name, hidden in kept.items() if hidden == 2}
    assert read == {
        "branch",
        "waiting_phase",
        "waiting_next_step",
        "waiting_since",
        "issue_url",
        "pull_request_url",
        "log_version",
    }
    assert {"status", "updated_at", "waiting"} <= indexed
    assert not read & indexed


def test_the_waiting_column_follows_the_log_as_it_changes(tmp_path: Path) -> None:
    """It holds the situation of the log's `waiting`, and NULL without one."""
    path = tmp_path / "wonka.db"
    store = SQLiteStore(path)
    issue = IssueReference("acme", "widgets", 42)
    waiting = {
        "situation": "attention",
        "phase": "Stopped: the work did not finish",
        "next_step": "Comment on the draft pull request.",
        "since": "2026-12-01T10:00:00+00:00",
    }

    def column() -> object:
        with closing(sqlite3.connect(path)) as connection:
            return connection.execute("SELECT waiting FROM issues").fetchone()[0]

    store.save_log(issue, {"version": 1, "status": "pr_open", "waiting": waiting})
    assert column() == "attention"
    store.save_log(issue, {"version": 1, "status": "pr_open", "waiting": None})
    assert column() is None
    store.save_log(issue, {"version": 1, "status": "planned"})
    assert column() is None

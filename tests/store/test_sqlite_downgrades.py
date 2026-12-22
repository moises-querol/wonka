"""Every schema revision's downgrade, and the safeguards of `schema.downgrade`."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory
from revisions import HEAD, NEXT, after_head

from wonka.git import IssueReference
from wonka.store import Lesson, Outage, SchemaChangedError, UsageRow, schema
from wonka.store.sqlite import SQLiteStore

Move = Callable[[Path, str], None]
Schema = Callable[[Path], dict[str, object]]
SLUG = "acme/widgets"
ISSUE = IssueReference("acme", "widgets", 42)
CHILD = IssueReference("acme", "widgets", 43)
# The shipped revisions, newest first, each with the one before it.
SHIPPED = [
    (step.revision, step.down_revision or "base")
    for step in ScriptDirectory.from_config(
        schema._config(schema.VERSION_LOCATIONS)
    ).walk_revisions()
]
# A revision that adds a column to `issues`, which lessons and sub-issues
# point at, so its downgrade copies a table others reference.
SUMMARY_UPGRADE = """
with op.batch_alter_table("issues") as batch:
    batch.add_column(sa.Column("summary", sa.Text()))
op.execute("UPDATE issues SET summary = upper(title)")
"""
SUMMARY_DOWNGRADE = """
with op.batch_alter_table("issues") as batch:
    batch.drop_column("summary")
"""


def _value(value: object) -> object:
    """A JSON object parsed, since a downgrade may order its keys anew."""
    if isinstance(value, str) and value.startswith("{"):
        return json.loads(value)
    return value


def _rows(path: Path) -> dict[str, list[tuple[object, ...]]]:
    """Every row of every table but `alembic_version`, in a stable order."""
    with closing(sqlite3.connect(path)) as connection:
        tables = [
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name != 'alembic_version'"
            )
        ]
        return {
            table: sorted(
                (
                    tuple(map(_value, row))
                    for row in connection.execute(f"SELECT * FROM {table}")  # noqa: S608
                ),
                key=repr,
            )
            for table in tables
        }


def _log(title: str, runs: int) -> dict[str, object]:
    return {
        "issue": {"title": title},
        "status": "planned",
        "runs": [
            {
                "run": run,
                "trigger": "work",
                "started_at": f"2026-01-0{run}T00:00:00+00:00",
                "finished_at": None,
                "outcome": "failed" if run < runs else None,
                "rounds": [{"round": 1, "input": "go", "tests": None}],
                "model_calls": [],
            }
            for run in range(1, runs + 1)
        ],
    }


def _populated(path: Path) -> SQLiteStore:
    """A store at the head with rows in every table, markers among them."""
    store = SQLiteStore(path)
    store.save_log(ISSUE, _log("Fix it", 2))
    step = {
        "step": "program",
        "command": ["pytest"],
        "image": "python:3.13",
        "exit_code": 1,
        "timed_out": False,
        "output_tail": "failed\n",
        "started_at": "2026-01-02T00:00:00+00:00",
    }
    store.add_code_step(ISSUE, {**step, "step": "install", "exit_code": 0}, None)
    store.add_code_step(ISSUE, step, 2)
    # Its usage is what the revision of the `usage` table fills its rows from.
    planning = {
        "model": "m",
        "started_at": "2026-01-01T12:00:00+00:00",
        "usage": {"input_tokens": 1000, "output_tokens": 0},
    }
    store.save_log(
        CHILD, {**_log("Child", 1), "repository": SLUG, "planning": [planning]}
    )
    store.save_log(IssueReference("acme", "widgets", 45), _log("Not started", 0))
    store.save_plan(CHILD, "child plan")
    store.set_parent(CHILD, ISSUE)
    store.set_parent(IssueReference("acme", "widgets", 44), CHILD)
    store.add_lessons(
        SLUG,
        "implement",
        lambda _: [
            Lesson("- Always a.", "learned", CHILD, "https://example.com/1"),
            Lesson("- Always b.", "person"),
        ],
    )
    store.save_baseline(SLUG, "abc123")
    row = UsageRow("2026-01-01T12", "plan", "m", "", requests=1, input=1000)
    store.save_usage(CHILD, SLUG, [row])
    store.record_outage(Outage("model", "2026-01-01T00:00:00+00:00", "unavailable"))
    return store


def _revision(path: Path) -> str | None:
    return schema.current(path)


@pytest.mark.parametrize(("revision", "before"), SHIPPED)
def test_each_revision_downgrades_to_the_schema_and_rows_before_it(
    tmp_path: Path,
    revision: str,
    before: str,
    database_at: Move,
    database_down_to: Move,
    schema_of: Schema,
) -> None:
    path = tmp_path / "wonka.db"
    _populated(path)
    database_down_to(path, before)
    earlier, rows = schema_of(path), _rows(path)

    database_at(path, revision)
    later = schema_of(path)
    database_down_to(path, before)

    assert schema_of(path) == earlier
    assert _rows(path) == rows
    assert _revision(path) == (None if before == "base" else before)
    database_at(path, revision)
    assert schema_of(path) == later


def test_a_downgrade_drops_the_added_column_and_keeps_every_row(
    tmp_path: Path, add_revision: Callable[..., None], schema_of: Schema
) -> None:
    path = tmp_path / "wonka.db"
    _populated(path)
    earlier, rows = schema_of(path), _rows(path)
    add_revision(NEXT, HEAD, "summarise issues", SUMMARY_UPGRADE, SUMMARY_DOWNGRADE)
    SQLiteStore(path).log(ISSUE)
    with closing(sqlite3.connect(path)) as connection:
        summaries = connection.execute(
            "SELECT number, summary FROM issues ORDER BY number"
        ).fetchall()
    assert summaries == [(42, "FIX IT"), (43, "CHILD"), (44, None), (45, "NOT STARTED")]

    backup = schema.downgrade(path, tmp_path / "locks", HEAD, lambda: False)

    assert _revision(path) == HEAD
    assert schema_of(path) == earlier
    assert _rows(path) == rows
    assert backup == schema.backup_path(path, NEXT)
    assert schema._problem(backup) is None
    assert schema.current(backup) == NEXT
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def _dump(path: Path) -> list[str]:
    """The database's exact schema SQL and rows, to compare byte for byte."""
    with closing(sqlite3.connect(path)) as connection:
        return list(connection.iterdump())


def _at_next(path: Path, add_revision: Callable[..., None]) -> None:
    _populated(path)
    add_revision(NEXT, HEAD, "summarise issues", SUMMARY_UPGRADE, SUMMARY_DOWNGRADE)
    SQLiteStore(path).log(ISSUE)


def test_a_failed_downgrade_leaves_the_database_exactly_as_it_was(
    tmp_path: Path, add_revision: Callable[..., None]
) -> None:
    """The steps that ran before the failing one roll back too."""
    path = tmp_path / "wonka.db"
    _at_next(path, add_revision)
    add_revision(
        after_head(2),
        NEXT,
        "break on the way down",
        'op.execute("CREATE TABLE extra (id INTEGER PRIMARY KEY)")',
        'op.execute("ALTER TABLE missing DROP COLUMN x")',
    )
    SQLiteStore(path).log(ISSUE)
    add_revision(
        after_head(3),
        after_head(2),
        "drop outages on the way down",
        "pass",
        'op.execute("DELETE FROM outages")\nop.execute("DROP TABLE extra")',
    )
    SQLiteStore(path).log(ISSUE)
    before = _dump(path)

    with pytest.raises(
        ValueError,
        match=rf"{path}: the downgrade of schema revision {after_head(2)} "
        r"\(break on the way down\) failed, so the database was left as it was",
    ):
        schema.downgrade(path, tmp_path / "locks", HEAD, lambda: False)

    assert _dump(path) == before
    assert _revision(path) == after_head(3)


@pytest.mark.parametrize("target", [HEAD, "head", NEXT])
def test_a_downgrade_to_a_revision_not_below_the_current_one_is_refused(
    tmp_path: Path, add_revision: Callable[..., None], target: str
) -> None:
    path = tmp_path / "wonka.db"
    _populated(path)
    add_revision(NEXT, HEAD, "summarise issues", SUMMARY_UPGRADE, SUMMARY_DOWNGRADE)
    before = _dump(path)

    with pytest.raises(
        ValueError, match=rf"{path} has schema revision {HEAD}, so there is nothing"
    ):
        schema.downgrade(path, tmp_path / "locks", target, lambda: False)

    assert _dump(path) == before
    assert list(tmp_path.glob("*.backup")) == []


def test_a_downgrade_to_an_unknown_revision_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    _populated(path)

    with pytest.raises(ValueError, match=r"No schema revision 0042: this Wonka knows"):
        schema.downgrade(path, tmp_path / "locks", "0042", lambda: False)

    assert _revision(path) == schema.head()


def test_a_downgrade_of_a_database_from_a_newer_wonka_is_refused(
    tmp_path: Path,
) -> None:
    path = tmp_path / "wonka.db"
    _populated(path)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE alembic_version SET version_num = '9999'")

    with pytest.raises(SchemaChangedError, match="schema revision 9999, newer"):
        schema.downgrade(path, tmp_path / "locks", "base", lambda: False)


def test_a_process_holding_an_issue_refuses_to_downgrade(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    store = _populated(path)

    with store.hold(ISSUE), pytest.raises(RuntimeError, match="holds an issue"):
        store.downgrade("base")

    assert _revision(path) == schema.head()


def test_a_downgrade_whose_backup_fails_its_check_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, add_revision: Callable[..., None]
) -> None:
    path = tmp_path / "wonka.db"
    _at_next(path, add_revision)
    before = _dump(path)
    monkeypatch.setattr(
        schema, "_copy", lambda source, target: target.write_bytes(b"torn" * 1024)
    )
    backup = schema.backup_path(path, NEXT)

    with pytest.raises(ValueError, match=r"failed its check.*was not downgraded"):
        schema.downgrade(path, tmp_path / "locks", HEAD, lambda: False)

    assert not backup.exists()
    assert _dump(path) == before


def test_a_downgrade_to_base_drops_the_schema_and_a_store_builds_it_again(
    tmp_path: Path,
) -> None:
    path = tmp_path / "wonka.db"
    store = _populated(path)

    backup = store.downgrade("base")

    assert _revision(path) is None
    assert backup.name == f"wonka.db.v{schema.head()}.backup"
    assert set(_rows(path)) == set()
    assert SQLiteStore(path).baseline(SLUG) is None
    assert _revision(path) == schema.head()
    assert SQLiteStore(backup).baseline(SLUG) == "abc123"


def test_a_store_running_on_a_downgraded_database_stops(
    tmp_path: Path, add_revision: Callable[..., None]
) -> None:
    """Its next transaction says how to go on, rather than upgrading again."""
    path = tmp_path / "wonka.db"
    _at_next(path, add_revision)
    running = SQLiteStore(path)
    running.log(ISSUE)

    SQLiteStore(path).downgrade(HEAD)

    with pytest.raises(SchemaChangedError) as raised:
        running.log(ISSUE)
    message = str(raised.value)
    assert f"schema revision {HEAD}, older than revision {NEXT}" in message
    assert "wonka db downgrade" in message
    assert "install the older Wonka" in message
    assert _revision(path) == HEAD


def test_an_upgrade_stops_at_the_revision_asked_for(
    tmp_path: Path, add_revision: Callable[..., None]
) -> None:
    path = tmp_path / "wonka.db"
    _populated(path)
    add_revision(NEXT, HEAD, "summarise issues", SUMMARY_UPGRADE, SUMMARY_DOWNGRADE)
    add_revision(after_head(2), NEXT, "nothing", "pass", "pass")
    store = SQLiteStore(path)

    store.upgrade(NEXT)

    assert _revision(path) == NEXT
    assert schema.backup_path(path, HEAD).exists()
    with pytest.raises(
        ValueError, match=rf"past {HEAD}: only `wonka db downgrade {HEAD}`"
    ):
        store.upgrade(HEAD)
    store.upgrade(NEXT)
    assert _revision(path) == NEXT


def test_history_lists_the_revisions_oldest_first(
    add_revision: Callable[..., None],
) -> None:
    add_revision(NEXT, HEAD, "summarise issues", SUMMARY_UPGRADE, SUMMARY_DOWNGRADE)

    history = schema.history()
    assert [revision.id for revision in history] == [
        f"{number:04d}" for number in range(1, int(NEXT) + 1)
    ]
    assert history[-1] == schema.Revision(NEXT, "summarise issues")


def test_a_missing_database_has_no_revision_and_is_not_created(tmp_path: Path) -> None:
    assert schema.current(tmp_path / "wonka.db") is None
    assert not (tmp_path / "wonka.db").exists()

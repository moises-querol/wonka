"""The SQLite store's schema revision, its upgrades, and the copy before one."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from alembic.script import ScriptDirectory

from wonka.git import IssueReference
from wonka.store import Lesson, Outage, SchemaChangedError, schema
from wonka.store.sqlite import SQLiteStore

# The `add_revision` fixture: id, the revision before, summary, upgrade body.
AddRevision = Callable[[str, str, str, str], None]
SLUG = "acme/widgets"
ISSUE = IssueReference("acme", "widgets", 42)
CHILD = IssueReference("acme", "widgets", 43)
NOTE_BASELINES = """
    op.execute("ALTER TABLE baselines ADD COLUMN note TEXT")
    op.execute("UPDATE baselines SET note = 'tree ' || substr(tree, 1, 3)")
"""


def _revision(path: Path) -> str:
    with closing(sqlite3.connect(path)) as connection:
        (revision,) = connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()
    return str(revision)


def _columns(path: Path, table: str) -> list[str]:
    with closing(sqlite3.connect(path)) as connection:
        return [row[1] for row in connection.execute(f"PRAGMA table_info({table})")]


def _dump(path: Path) -> dict[str, list[tuple[object, ...]]]:
    """The database's schema and every row of every table, to compare."""
    with closing(sqlite3.connect(path)) as connection:
        tables = [
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        ]
        found = {
            "schema": connection.execute(
                "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
            ).fetchall()
        }
        for table in tables:
            found[table] = connection.execute(
                f"SELECT * FROM {table} ORDER BY rowid"  # noqa: S608
            ).fetchall()
    return found


def _populated(path: Path) -> SQLiteStore:
    """A store at the shipped head with rows in every table."""
    store = SQLiteStore(path)
    store.save_log(ISSUE, {"issue": {"title": "Fix it"}, "status": "planned"})
    store.save_plan(ISSUE, "plan")
    store.save_plan(CHILD, "child plan")
    store.set_parent(CHILD, ISSUE)
    store.add_lessons(
        SLUG,
        "implement",
        lambda _: [
            Lesson("- Always a.", "learned", ISSUE, "https://example.com/1"),
            Lesson("- Always b.", "person"),
        ],
    )
    store.save_baseline(SLUG, "abc123")
    store.add_daily_tokens(SLUG, date(2026, 1, 1), 1000)
    store.record_outage(Outage("model", "2026-01-01T00:00:00+00:00", "unavailable"))
    return store


def test_the_shipped_revisions_form_one_line_from_0001() -> None:
    script = ScriptDirectory.from_config(schema._config(schema.VERSION_LOCATIONS))

    assert len(script.get_heads()) == 1
    assert script.get_bases() == ["0001"]
    assert schema.head() == script.get_current_head()


def test_a_new_database_is_at_the_head_revision_and_needs_no_backup(
    tmp_path: Path,
) -> None:
    path = tmp_path / "wonka.db"
    SQLiteStore(path).save_baseline(SLUG, "abc123")

    assert _revision(path) == schema.head()
    assert list(tmp_path.glob("*.backup")) == []


def test_an_older_database_is_backed_up_then_upgraded_keeping_every_row(
    tmp_path: Path, add_revision: AddRevision
) -> None:
    path = tmp_path / "wonka.db"
    _populated(path)
    before = _dump(path)
    add_revision("0003", "0002", "note baselines", NOTE_BASELINES)

    store = SQLiteStore(path)

    assert store.baseline(SLUG) == "abc123"
    assert _revision(path) == "0003"
    after = _dump(path)
    for table in ("repositories", "issues", "lessons", "budgets", "outages"):
        assert after[table] == before[table], table
    assert after["baselines"] == [(*row, "tree abc") for row in before["baselines"]]
    backup = store.backup_path("0002")
    assert backup.name == "wonka.db.v0002.backup"
    assert schema._problem(backup) is None
    assert _dump(backup) == before
    assert "note" not in _columns(backup, "baselines")


def test_a_database_short_of_the_head_is_upgraded_through_each_revision(
    tmp_path: Path,
    add_revision: AddRevision,
    database_at: Callable[[Path, str], None],
) -> None:
    path = tmp_path / "wonka.db"
    add_revision("0003", "0002", "note baselines", NOTE_BASELINES)
    database_at(path, "0002")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO repositories (host, owner, name) "
            "VALUES ('github.com', 'acme', 'widgets')"
        )
        connection.execute(
            "INSERT INTO baselines (repository_id, tree, updated_at) "
            "VALUES (1, 'abc123', '2026-01-01T00:00:00+00:00')"
        )
    add_revision(
        "0004",
        "0003",
        "shout notes",
        'op.execute("UPDATE baselines SET note = upper(note)")',
    )

    store = SQLiteStore(path)

    assert store.baseline(SLUG) == "abc123"
    assert _revision(path) == "0004"
    with closing(sqlite3.connect(path)) as connection:
        notes = connection.execute("SELECT note FROM baselines").fetchall()
    assert notes == [("TREE ABC",)]
    backups = [backup.name for backup in tmp_path.glob("*.backup")]
    assert backups == ["wonka.db.v0002.backup"]


def test_a_failed_revision_leaves_the_database_exactly_as_it_was(
    tmp_path: Path, add_revision: AddRevision
) -> None:
    """The DDL and data of the revisions before the failing one roll back."""
    path = tmp_path / "wonka.db"
    _populated(path)
    before = _dump(path)
    add_revision("0003", "0002", "note baselines", NOTE_BASELINES)
    add_revision(
        "0004",
        "0003",
        "add a table",
        """
        op.execute("CREATE TABLE extra (id INTEGER PRIMARY KEY)")
        op.execute("CREATE INDEX baselines_by_tree ON baselines (tree)")
        op.execute("DELETE FROM outages")
        """,
    )
    add_revision(
        "0005", "0004", "break", 'op.execute("ALTER TABLE missing ADD COLUMN x TEXT")'
    )

    with pytest.raises(
        ValueError, match=rf"{path}: schema revision 0005 \(break\) failed"
    ):
        SQLiteStore(path).baseline(SLUG)

    assert _dump(path) == before
    assert _revision(path) == "0002"


def _set_revision(path: Path, revision: str) -> None:
    """Set the revision as another process's upgrade would."""
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("UPDATE alembic_version SET version_num = ?", (revision,))


def test_a_database_from_a_newer_wonka_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    _populated(path)
    _set_revision(path, "9999")

    with pytest.raises(
        SchemaChangedError, match=rf"{path} has schema revision 9999.*Upgrade Wonka"
    ):
        SQLiteStore(path).baseline(SLUG)
    assert list(tmp_path.glob("*.backup")) == []


def test_an_upgrade_under_a_running_store_stops_its_next_read(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    store = _populated(path)
    _set_revision(path, "9999")

    with pytest.raises(SchemaChangedError) as raised:
        store.baseline(SLUG)

    message = str(raised.value)
    assert str(path) in message
    assert "schema revision 9999" in message
    assert f"revision {schema.head()} this Wonka reads" in message
    assert "Upgrade Wonka" in message


def test_an_upgrade_under_a_running_store_stops_its_next_write(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    store = _populated(path)
    _set_revision(path, "9999")

    with pytest.raises(SchemaChangedError):
        store.save_baseline(SLUG, "def456")

    _set_revision(path, schema.head())
    assert store.baseline(SLUG) == "abc123"


def test_a_store_behind_the_code_says_to_run_wonka_again(
    tmp_path: Path, add_revision: AddRevision
) -> None:
    """A store that upgraded before the code's head moved checks the new head."""
    path = tmp_path / "wonka.db"
    store = _populated(path)
    add_revision("0003", "0002", "note baselines", NOTE_BASELINES)

    with pytest.raises(
        SchemaChangedError,
        match=r"schema revision 0002, older than revision 0003.*Run Wonka again",
    ):
        store.baseline(SLUG)


def test_a_schema_changed_error_is_no_value_error() -> None:
    """Commands that go on past one issue's `ValueError` stop on it."""
    assert not issubclass(SchemaChangedError, ValueError)


def test_a_backup_that_fails_its_check_is_deleted_and_stops_the_upgrade(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, add_revision: AddRevision
) -> None:
    path = tmp_path / "wonka.db"
    _populated(path)
    add_revision("0003", "0002", "note baselines", NOTE_BASELINES)
    monkeypatch.setattr(
        schema, "_copy", lambda source, target: target.write_bytes(b"torn" * 1024)
    )
    backup = schema.backup_path(path, "0002")

    with pytest.raises(ValueError, match=rf"The copy of {path} at {backup} failed"):
        SQLiteStore(path).baseline(SLUG)

    assert not backup.exists()
    assert _revision(path) == "0002"
    assert "note" not in _columns(path, "baselines")


def test_a_good_backup_passes_its_check(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    _populated(path)

    backup = schema.back_up(path, schema.head())

    assert schema._problem(backup) is None
    assert _dump(backup) == _dump(path)


def test_a_new_database_writes_ahead(tmp_path: Path) -> None:
    SQLiteStore(tmp_path / "wonka.db").save_baseline("acme/widgets", "abc")

    with closing(sqlite3.connect(tmp_path / "wonka.db")) as connection:
        (mode,) = connection.execute("PRAGMA journal_mode").fetchone()
    assert mode == "wal"


def test_revision_0002_keeps_each_plan_as_json_sections_and_back(
    tmp_path: Path,
    database_at: Callable[[Path, str], None],
    database_down_to: Callable[[Path, str], None],
) -> None:
    path = tmp_path / "wonka.db"
    plans = {
        42: "Preamble.\n\n## Summary\nAdd it.\n\n```\n## code\n```\n## Steps\n1. a",
        43: "## Refused\nOut of scope.",
        44: None,
        45: "",
    }
    database_at(path, "0001")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO repositories (id, host, owner, name) "
            "VALUES (1, 'github.com', 'acme', 'widgets')"
        )
        connection.executemany(
            "INSERT INTO issues (repository_id, number, log, plan, created_at, "
            "updated_at) VALUES (1, ?, '{}', ?, 't0', 't1')",
            plans.items(),
        )

    store = SQLiteStore(path)

    for number, plan in plans.items():
        assert store.plan(IssueReference("acme", "widgets", number)) == plan
    assert _revision(path) == "0002"
    with closing(sqlite3.connect(path)) as connection:
        stored = connection.execute(
            "SELECT number, json_extract(plan, '$.preamble'), "
            "json_extract(plan, '$.sections[0].title'), "
            "json_array_length(plan, '$.sections'), updated_at "
            "FROM issues ORDER BY number"
        ).fetchall()
    assert stored == [
        (42, "Preamble.\n\n", "Summary", 2, "t1"),
        (43, "", "Refused", 1, "t1"),
        (44, None, None, None, "t1"),
        (45, "", None, 0, "t1"),
    ]

    database_down_to(path, "0001")

    with closing(sqlite3.connect(path)) as connection:
        rows = connection.execute("SELECT number, plan FROM issues").fetchall()
    assert dict(rows) == plans

"""`wonka db`: the schema revision of the workspace's database, up and down."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from revisions import HEAD, NEXT

from wonka import cli
from wonka.setup import prompts as setup_prompts
from wonka.store import schema
from wonka.store.sqlite import SQLiteStore

SLUG = "acme/widgets"
NOTE_UPGRADE = """
with op.batch_alter_table("baselines") as batch:
    batch.add_column(sa.Column("note", sa.Text()))
op.execute("UPDATE baselines SET note = 'tree ' || tree")
"""
NOTE_DOWNGRADE = """
with op.batch_alter_table("baselines") as batch:
    batch.drop_column("note")
"""


@pytest.fixture
def database(tmp_path: Path) -> Path:
    return tmp_path / "workspace" / "wonka.db"


@pytest.fixture
def at_next(database: Path, add_revision: Callable[..., None]) -> Path:
    """The workspace's database with a baseline, at a test revision after the head."""
    SQLiteStore(database).save_baseline(SLUG, "abc123")
    add_revision(NEXT, HEAD, "note baselines", NOTE_UPGRADE, NOTE_DOWNGRADE)
    SQLiteStore(database).baseline(SLUG)
    return database


def _columns(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as connection:
        return [row[1] for row in connection.execute("PRAGMA table_info(baselines)")]


def test_current_prints_the_revision_and_the_head(
    at_next: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["db", "current"]) == 0

    assert capsys.readouterr().out == (
        f"Database: {at_next}\nRevision: {NEXT}\nHead:     {NEXT}\n"
    )


def test_current_of_a_missing_database_creates_none(
    database: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["db", "current"]) == 0

    assert "Revision: base (no schema)" in capsys.readouterr().out
    assert not database.exists()


def test_history_marks_the_current_revision(
    at_next: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    SQLiteStore(at_next).downgrade(HEAD)

    assert cli.main(["db", "history"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "  base  No schema"
    assert len(lines) == int(NEXT) + 1
    assert [line for line in lines if line.startswith("*")] == [lines[-2]]
    assert lines[-2].startswith(f"* {HEAD}  ")
    assert lines[-2].endswith("  (current)")
    assert lines[-1] == f"  {NEXT}  note baselines"


def test_upgrade_takes_the_database_to_the_head(
    database: Path,
    add_revision: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    SQLiteStore(database).save_baseline(SLUG, "abc123")
    add_revision(NEXT, HEAD, "note baselines", NOTE_UPGRADE, NOTE_DOWNGRADE)

    assert cli.main(["db", "upgrade"]) == 0

    assert schema.current(database) == NEXT
    assert capsys.readouterr().out == (
        f"Upgraded {database} from {HEAD} to {NEXT}.\n"
        f"The copy from before is at {database}.v{HEAD}.backup.\n"
    )


def test_upgrade_to_a_revision_stops_there(
    database: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["db", "upgrade", HEAD]) == 0
    assert cli.main(["db", "upgrade", HEAD]) == 0

    assert schema.current(database) == HEAD
    assert capsys.readouterr().out == (
        f"Upgraded {database} from base (no schema) to {HEAD}.\n"
        f"{database} is at schema revision {HEAD} already.\n"
    )


def test_downgrade_with_yes_drops_the_column_and_keeps_the_rows(
    at_next: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["db", "downgrade", HEAD, "--yes"]) == 0

    out = capsys.readouterr().out
    assert (
        f"from schema revision {NEXT} to {HEAD}, undoing:\n  {NEXT}  note baselines\n"
        in out
    )
    assert f"copying the database to {at_next}.v{NEXT}.backup" in out
    assert out.endswith(
        f"Downgraded {at_next} to {HEAD}.\n"
        f"The copy from before is at {at_next}.v{NEXT}.backup.\n"
    )
    assert schema.current(at_next) == HEAD
    assert "note" not in _columns(at_next)
    with closing(sqlite3.connect(at_next)) as connection:
        assert connection.execute("SELECT tree FROM baselines").fetchall() == [
            ("abc123",)
        ]


def test_downgrade_without_a_terminal_or_yes_changes_nothing(
    at_next: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(setup_prompts, "terminal", lambda: False)

    with pytest.raises(SystemExit) as raised:
        cli.main(["db", "downgrade", HEAD])

    assert raised.value.code == 2
    assert "pass --yes" in capsys.readouterr().err
    assert schema.current(at_next) == NEXT
    assert not schema.backup_path(at_next, NEXT).exists()


@pytest.mark.parametrize(
    ("answer", "code", "revision"), [(False, 1, NEXT), (True, 0, HEAD)]
)
def test_downgrade_on_a_terminal_asks_first(
    at_next: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: bool,
    code: int,
    revision: str,
) -> None:
    questions: list[str] = []
    monkeypatch.setattr(setup_prompts, "terminal", lambda: True)

    def confirm(question: str, default: bool = False) -> bool:
        questions.append(question)
        return answer

    monkeypatch.setattr(setup_prompts, "confirm", confirm)

    assert cli.main(["db", "downgrade", HEAD]) == code

    assert questions == ["Downgrade the database?"]
    assert schema.current(at_next) == revision
    assert ("Nothing changed." in capsys.readouterr().out) is not answer


def test_downgrade_to_a_revision_not_below_is_refused_before_asking(
    at_next: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["db", "downgrade", NEXT, "--yes"])

    assert raised.value.code == 2
    assert f"nothing to downgrade to {NEXT}" in capsys.readouterr().err
    assert schema.current(at_next) == NEXT


def test_a_workspace_can_be_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "other"

    assert cli.main(["db", "upgrade", "--workspace", str(other)]) == 0

    assert schema.current(other / "wonka.db") == schema.head()
    assert not (tmp_path / "workspace" / "wonka.db").exists()
    assert str(other / "wonka.db") in capsys.readouterr().out


@pytest.fixture
def elsewhere(tmp_path: Path, config_file: Path) -> Path:
    """A database set outside the workspace."""
    database = tmp_path / "data" / "state.db"
    with config_file.open("a", encoding="utf-8") as config:
        config.write(f'database = "{database}"\n')
    return database


def test_the_configured_database_is_the_one_upgraded(
    tmp_path: Path, elsewhere: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["db", "upgrade"]) == 0

    assert schema.current(elsewhere) == schema.head()
    assert not (tmp_path / "workspace" / "wonka.db").exists()
    assert str(elsewhere) in capsys.readouterr().out


def test_a_named_workspace_opens_its_wonka_db_whatever_the_configured_one(
    tmp_path: Path, elsewhere: Path
) -> None:
    other = tmp_path / "other"

    assert cli.main(["db", "upgrade", "--workspace", str(other)]) == 0

    assert schema.current(other / "wonka.db") == schema.head()
    assert not elsewhere.exists()


def test_a_missing_configured_database_beside_an_old_one_is_refused(
    database: Path, elsewhere: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    SQLiteStore(database).save_baseline(SLUG, "abc123")

    with pytest.raises(SystemExit) as raised:
        cli.main(["db", "upgrade"])

    assert raised.value.code == 2
    error = capsys.readouterr().err
    assert str(elsewhere) in error
    assert str(database) in error
    assert not elsewhere.parent.exists()

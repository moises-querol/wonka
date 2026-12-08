"""`wonka db`: the schema revision of the workspace's database, up and down."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from wonka import cli
from wonka.setup import command as setup_command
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
def at_0005(database: Path, add_revision: Callable[..., None]) -> Path:
    """The workspace's database with a baseline, at a test revision 0005."""
    SQLiteStore(database).save_baseline(SLUG, "abc123")
    add_revision("0005", "0004", "note baselines", NOTE_UPGRADE, NOTE_DOWNGRADE)
    SQLiteStore(database).baseline(SLUG)
    return database


def _columns(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as connection:
        return [row[1] for row in connection.execute("PRAGMA table_info(baselines)")]


def test_current_prints_the_revision_and_the_head(
    at_0005: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["db", "current"]) == 0

    assert capsys.readouterr().out == (
        f"Database: {at_0005}\nRevision: 0005\nHead:     0005\n"
    )


def test_current_of_a_missing_database_creates_none(
    database: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["db", "current"]) == 0

    assert "Revision: base (no schema)" in capsys.readouterr().out
    assert not database.exists()


def test_history_marks_the_current_revision(
    at_0005: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    SQLiteStore(at_0005).downgrade("0004")

    assert cli.main(["db", "history"]) == 0

    assert capsys.readouterr().out == (
        "  base  No schema\n"
        "  0001  Create the schema.\n"
        "  0002  Keep each plan as JSON sections.\n"
        "  0003  Keep each finished issue's history.\n"
        "* 0004  Keep each run of an issue in its own row.  (current)\n"
        "  0005  note baselines\n"
    )


def test_upgrade_takes_the_database_to_the_head(
    database: Path,
    add_revision: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    SQLiteStore(database).save_baseline(SLUG, "abc123")
    add_revision("0005", "0004", "note baselines", NOTE_UPGRADE, NOTE_DOWNGRADE)

    assert cli.main(["db", "upgrade"]) == 0

    assert schema.current(database) == "0005"
    assert capsys.readouterr().out == (
        f"Upgraded {database} from 0004 to 0005.\n"
        f"The copy from before is at {database}.v0004.backup.\n"
    )


def test_upgrade_to_a_revision_stops_there(
    database: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["db", "upgrade", "0004"]) == 0
    assert cli.main(["db", "upgrade", "0004"]) == 0

    assert schema.current(database) == "0004"
    assert capsys.readouterr().out == (
        f"Upgraded {database} from base (no schema) to 0004.\n"
        f"{database} is at schema revision 0004 already.\n"
    )


def test_downgrade_with_yes_drops_the_column_and_keeps_the_rows(
    at_0005: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["db", "downgrade", "0004", "--yes"]) == 0

    out = capsys.readouterr().out
    assert "from schema revision 0005 to 0004, undoing:\n  0005  note baselines\n" in (
        out
    )
    assert f"copying the database to {at_0005}.v0005.backup" in out
    assert out.endswith(
        f"Downgraded {at_0005} to 0004.\n"
        f"The copy from before is at {at_0005}.v0005.backup.\n"
    )
    assert schema.current(at_0005) == "0004"
    assert "note" not in _columns(at_0005)
    with closing(sqlite3.connect(at_0005)) as connection:
        assert connection.execute("SELECT tree FROM baselines").fetchall() == [
            ("abc123",)
        ]


def test_downgrade_without_a_terminal_or_yes_changes_nothing(
    at_0005: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(setup_command, "terminal", lambda: False)

    with pytest.raises(SystemExit) as raised:
        cli.main(["db", "downgrade", "0004"])

    assert raised.value.code == 2
    assert "pass --yes" in capsys.readouterr().err
    assert schema.current(at_0005) == "0005"
    assert not schema.backup_path(at_0005, "0005").exists()


@pytest.mark.parametrize(
    ("answer", "code", "revision"), [(False, 1, "0005"), (True, 0, "0004")]
)
def test_downgrade_on_a_terminal_asks_first(
    at_0005: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: bool,
    code: int,
    revision: str,
) -> None:
    questions: list[str] = []
    monkeypatch.setattr(setup_command, "terminal", lambda: True)

    def confirm(question: str, default: bool = False) -> bool:
        questions.append(question)
        return answer

    monkeypatch.setattr(setup_command, "confirm", confirm)

    assert cli.main(["db", "downgrade", "0004"]) == code

    assert questions == ["Downgrade the database?"]
    assert schema.current(at_0005) == revision
    assert ("Nothing changed." in capsys.readouterr().out) is not answer


def test_downgrade_to_a_revision_not_below_is_refused_before_asking(
    at_0005: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as raised:
        cli.main(["db", "downgrade", "0005", "--yes"])

    assert raised.value.code == 2
    assert "nothing to downgrade to 0005" in capsys.readouterr().err
    assert schema.current(at_0005) == "0005"


def test_a_workspace_can_be_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = tmp_path / "other"

    assert cli.main(["db", "upgrade", "--workspace", str(other)]) == 0

    assert schema.current(other / "wonka.db") == schema.head()
    assert not (tmp_path / "workspace" / "wonka.db").exists()
    assert str(other / "wonka.db") in capsys.readouterr().out

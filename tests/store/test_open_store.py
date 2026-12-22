"""How callers get a workspace's store, and how another takes its place."""

from __future__ import annotations

import pickle
from pathlib import Path

import pytest

from wonka import cli
from wonka.git import IssueReference
from wonka.settings import database_path, workspace_root, workspace_store
from wonka.store import DATABASE, DatabaseMovedError, open_store, schema, substitute
from wonka.store.sqlite import SQLiteStore


def test_a_workspace_has_one_store(tmp_path: Path) -> None:
    assert open_store(tmp_path, tmp_path / DATABASE) is open_store(
        tmp_path, tmp_path / DATABASE
    )
    assert open_store(tmp_path, tmp_path / DATABASE) is not open_store(
        tmp_path / "other", tmp_path / "other" / DATABASE
    )


def test_a_substitute_serves_the_workspace_while_the_block_runs(tmp_path: Path) -> None:
    original = open_store(tmp_path, tmp_path / DATABASE)
    double = SQLiteStore(tmp_path / "double.db")

    with substitute(tmp_path, double):
        assert open_store(tmp_path, tmp_path / DATABASE) is double

    assert open_store(tmp_path, tmp_path / DATABASE) is original


def test_a_substitute_replaces_the_configured_workspace_store(tmp_path: Path) -> None:
    double = SQLiteStore(tmp_path / "double.db")

    with substitute(workspace_root(), double):
        assert workspace_store() is double

    assert workspace_store() is open_store(workspace_root(), database_path())


SLUG = "acme/widgets"
ISSUE = IssueReference("acme", "widgets", 42)


@pytest.fixture
def elsewhere(tmp_path: Path, config_file: Path) -> Path:
    """A database set outside the workspace, in a folder of its own."""
    database = tmp_path / "data" / "state.db"
    with config_file.open("a", encoding="utf-8") as config:
        config.write(f'database = "{database}"\n')
    return database


def test_the_database_is_the_workspace_wonka_db_by_default(tmp_path: Path) -> None:
    workspace_store().save_baseline(SLUG, "abc123")

    assert database_path() == tmp_path / "workspace" / DATABASE
    assert schema.current(tmp_path / "workspace" / DATABASE) == schema.head()


def test_a_configured_database_holds_the_state_and_the_holds_stay_in_the_workspace(
    tmp_path: Path, elsewhere: Path
) -> None:
    store = workspace_store()

    with store.hold(ISSUE):
        store.save_baseline(SLUG, "abc123")
        assert store.held(ISSUE)
        assert (tmp_path / "workspace" / "locks" / "acme" / "widgets").is_dir()

    assert schema.current(elsewhere) == schema.head()
    assert not (tmp_path / "workspace" / DATABASE).exists()
    assert (elsewhere.parent / "locks").is_dir()
    assert not (elsewhere.parent / "locks" / "acme").exists()


def test_the_schema_backups_sit_beside_the_configured_database(
    elsewhere: Path,
) -> None:
    store = workspace_store()

    assert isinstance(store, SQLiteStore)
    assert store.backup_path(schema.head()) == (
        elsewhere.parent / f"state.db.v{schema.head()}.backup"
    )


def test_a_missing_database_beside_an_old_one_stops_and_creates_nothing(
    tmp_path: Path, elsewhere: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old = tmp_path / "workspace" / DATABASE
    SQLiteStore(old).save_baseline(SLUG, "abc123")
    elsewhere.parent.mkdir()

    with pytest.raises(DatabaseMovedError) as raised:
        workspace_store()
    with pytest.raises(SystemExit) as exited:
        cli.main(["usage"])

    assert exited.value.code == 2

    assert str(elsewhere) in str(raised.value)
    assert str(old) in str(raised.value)
    assert str(elsewhere) in capsys.readouterr().err
    assert list(elsewhere.parent.iterdir()) == []


def test_a_missing_database_with_no_old_one_starts_empty(elsewhere: Path) -> None:
    workspace_store().save_baseline(SLUG, "abc123")

    assert schema.current(elsewhere) == schema.head()


def test_a_store_sent_to_another_process_keeps_its_holds_folder(
    tmp_path: Path, elsewhere: Path
) -> None:
    store = workspace_store()
    sent = pickle.loads(pickle.dumps(store))  # noqa: S301

    with store.hold(ISSUE):
        assert sent.held(ISSUE)

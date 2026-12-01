"""How callers get a workspace's store, and how another takes its place."""

from __future__ import annotations

from pathlib import Path

from wonka.settings import workspace_root, workspace_store
from wonka.store import open_store, substitute
from wonka.store.sqlite import SQLiteStore


def test_a_workspace_has_one_store(tmp_path: Path) -> None:
    assert open_store(tmp_path) is open_store(tmp_path)
    assert open_store(tmp_path) is not open_store(tmp_path / "other")


def test_a_substitute_serves_the_workspace_while_the_block_runs(tmp_path: Path) -> None:
    original = open_store(tmp_path)
    double = SQLiteStore(tmp_path / "double.db")

    with substitute(tmp_path, double):
        assert open_store(tmp_path) is double

    assert open_store(tmp_path) is original


def test_a_substitute_replaces_the_configured_workspace_store(tmp_path: Path) -> None:
    double = SQLiteStore(tmp_path / "double.db")

    with substitute(workspace_root(), double):
        assert workspace_store() is double

    assert workspace_store() is open_store(workspace_root())

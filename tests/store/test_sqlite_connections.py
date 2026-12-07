"""How the SQLite store keeps one connection per thread and process."""

from __future__ import annotations

import os
import pickle
import sqlite3
import threading
from pathlib import Path

import pytest

from wonka.store import Lesson
from wonka.store import sqlite as sqlite_store
from wonka.store.sqlite import SQLiteStore

SLUG = "acme/widgets"


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[sqlite3.Connection]:
    """Every connection the store opens, in order."""
    connections: list[sqlite3.Connection] = []
    connect = sqlite_store.schema.connect

    def counting(path: Path) -> sqlite3.Connection:
        connections.append(connect(path))
        return connections[-1]

    monkeypatch.setattr(sqlite_store.schema, "connect", counting)
    return connections


@pytest.fixture
def store(tmp_path: Path, opened: list[sqlite3.Connection]) -> SQLiteStore:
    """A store this thread has used, its connections no longer counted."""
    store = SQLiteStore(tmp_path / "wonka.db")
    store.save_baseline(SLUG, "abc123")
    used = opened[-1]
    opened.clear()
    opened.append(used)
    return store


def test_a_thread_reuses_its_connection(
    store: SQLiteStore, opened: list[sqlite3.Connection]
) -> None:
    for _ in range(3):
        assert store.baseline(SLUG) == "abc123"

    assert len(opened) == 1


def test_each_thread_has_its_own_connection(
    store: SQLiteStore, opened: list[sqlite3.Connection]
) -> None:
    thread = threading.Thread(target=store.baseline, args=(SLUG,))
    thread.start()
    thread.join()

    assert len(opened) == 2


def test_a_failed_transaction_closes_its_connection(
    store: SQLiteStore, opened: list[sqlite3.Connection]
) -> None:
    def fail(_: list[Lesson]) -> list[Lesson]:
        raise RuntimeError("choose failed")

    with pytest.raises(RuntimeError, match="choose failed"):
        store.add_lessons(SLUG, "implement", fail)
    assert store.baseline(SLUG) == "abc123"

    assert len(opened) == 2
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")


def test_a_forked_process_opens_its_own_connection(
    store: SQLiteStore,
    opened: list[sqlite3.Connection],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = os.getpid()
    monkeypatch.setattr(sqlite_store.os, "getpid", lambda: parent + 1)

    assert store.baseline(SLUG) == "abc123"

    assert len(opened) == 2


def test_a_pickled_store_opens_its_own_connection(
    store: SQLiteStore, opened: list[sqlite3.Connection]
) -> None:
    copy = pickle.loads(pickle.dumps(store))  # noqa: S301

    assert copy.baseline(SLUG) == "abc123"
    # One connection checks the schema as the copy first opens it, one reads.
    assert len(opened) == 3
    assert copy.host == store.host

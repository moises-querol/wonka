"""Revision 0017: the last pass and clean-up times move from `last_pass` and
`last_clean` to the rows of `last_events`, and back."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from wonka.store.sqlite import SQLiteStore

DatabaseTo = Callable[[Path, str], None]
PASSED = "2026-12-22T10:00:00+00:00"
CLEANED = "2026-12-22T03:00:00+00:00"


def _keep(path: Path, table: str, at: str) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            f"INSERT INTO {table} (id, finished_at) VALUES (1, ?)",  # noqa: S608
            (at,),
        )


def _kept(path: Path, table: str) -> list[tuple[int, str]]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(
            f"SELECT id, finished_at FROM {table}"  # noqa: S608
        ).fetchall()


def test_both_times_move_to_last_events_and_back(
    tmp_path: Path, database_at: DatabaseTo, database_down_to: DatabaseTo
) -> None:
    path = tmp_path / "wonka.db"
    database_at(path, "0016")
    _keep(path, "last_pass", PASSED)
    _keep(path, "last_clean", CLEANED)

    database_at(path, "0017")

    with closing(sqlite3.connect(path)) as connection:
        rows = connection.execute(
            "SELECT kind, at FROM last_events ORDER BY kind"
        ).fetchall()
    assert rows == [("clean", CLEANED), ("pass", PASSED)]
    store = SQLiteStore(path)
    assert (store.last_pass(), store.last_clean()) == (PASSED, CLEANED)

    database_down_to(path, "0016")

    assert _kept(path, "last_pass") == [(1, PASSED)]
    assert _kept(path, "last_clean") == [(1, CLEANED)]


def test_an_empty_table_moves_as_no_row_either_way(
    tmp_path: Path, database_at: DatabaseTo, database_down_to: DatabaseTo
) -> None:
    path = tmp_path / "wonka.db"
    database_at(path, "0016")
    _keep(path, "last_clean", CLEANED)

    database_at(path, "0017")

    store = SQLiteStore(path)
    assert (store.last_pass(), store.last_clean()) == (None, CLEANED)

    database_down_to(path, "0016")

    assert _kept(path, "last_pass") == []
    assert _kept(path, "last_clean") == [(1, CLEANED)]


def test_a_kind_other_than_pass_or_clean_is_refused(
    tmp_path: Path, database_at: DatabaseTo
) -> None:
    path = tmp_path / "wonka.db"
    database_at(path, "0017")

    with (
        closing(sqlite3.connect(path)) as connection,
        pytest.raises(sqlite3.IntegrityError, match="ck_last_events_kind"),
    ):
        connection.execute("INSERT INTO last_events VALUES ('merge', ?)", (PASSED,))

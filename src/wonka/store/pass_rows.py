"""The SQL of `last_pass` and `last_clean`: when the last `work` pass
finished, and when the last clean-up started, each in one row."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Literal

_ONLY_ROW = 1

# The tables that each keep one time.
Table = Literal["last_pass", "last_clean"]

_RECORD: dict[Table, str] = {
    "last_pass": "INSERT INTO last_pass (id, finished_at) VALUES (?, ?) "
    "ON CONFLICT (id) DO UPDATE SET finished_at = excluded.finished_at",
    "last_clean": "INSERT INTO last_clean (id, finished_at) VALUES (?, ?) "
    "ON CONFLICT (id) DO UPDATE SET finished_at = excluded.finished_at",
}
_LAST: dict[Table, str] = {
    "last_pass": "SELECT finished_at FROM last_pass",
    "last_clean": "SELECT finished_at FROM last_clean",
}


def record(connection: sqlite3.Connection, table: Table, finished_at: datetime) -> None:
    """Replace the time kept in `table`."""
    connection.execute(
        _RECORD[table],
        (_ONLY_ROW, finished_at.astimezone(UTC).isoformat(timespec="seconds")),
    )


def last(connection: sqlite3.Connection, table: Table) -> str | None:
    """The time kept in `table`, or None before the first."""
    row = connection.execute(_LAST[table]).fetchone()
    return row[0] if row else None

"""The SQL of `last_pass`: when the last `work` pass finished, in one row."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

_ONLY_ROW = 1


def record(connection: sqlite3.Connection, finished_at: datetime) -> None:
    """Replace the time of the last pass."""
    connection.execute(
        "INSERT INTO last_pass (id, finished_at) VALUES (?, ?) "
        "ON CONFLICT (id) DO UPDATE SET finished_at = excluded.finished_at",
        (_ONLY_ROW, finished_at.astimezone(UTC).isoformat(timespec="seconds")),
    )


def last(connection: sqlite3.Connection) -> str | None:
    """When the last pass finished, or None before the first."""
    row = connection.execute("SELECT finished_at FROM last_pass").fetchone()
    return row[0] if row else None

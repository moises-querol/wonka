"""The SQL of `last_events`: when the last `work` pass finished, and when the
last clean-up started, each in the row of its kind."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from typing import Literal, get_args

# The kinds of event whose last time `last_events` keeps.
Kind = Literal["pass", "clean"]
PASS: Kind = "pass"  # noqa: S105 - a kind of event, not a password
CLEAN: Kind = "clean"
KINDS: tuple[Kind, ...] = get_args(Kind)

_RECORD = (
    "INSERT INTO last_events (kind, at) VALUES (?, ?) "
    "ON CONFLICT (kind) DO UPDATE SET at = excluded.at"
)
_LAST = "SELECT at FROM last_events WHERE kind = ?"


def record(connection: sqlite3.Connection, kind: Kind, at: datetime) -> None:
    """Replace the time kept for `kind`."""
    connection.execute(
        _RECORD, (kind, at.astimezone(UTC).isoformat(timespec="seconds"))
    )


def last(connection: sqlite3.Connection, kind: Kind) -> str | None:
    """The time kept for `kind`, or None before the first."""
    row = connection.execute(_LAST, (kind,)).fetchone()
    return row[0] if row else None

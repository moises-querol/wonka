"""The SQL of `usage`: what model calls used, per hour, issue, role, and model."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import fields
from datetime import date

from wonka.store.store import UsageGroup, UsageRow, UsageTotal

# The columns a row is keyed by, after its issue, and the ones that add up.
_KEY = ("hour", "role", "model", "effort")
_COUNTS = tuple(field.name for field in fields(UsageRow) if field.name not in _KEY)
_TOKENS = "usage.input + usage.output + usage.cache_read + usage.cache_write"
_INSERT = (
    "INSERT INTO usage (issue_repository_id, number, repository_id, "  # noqa: S608
    f"{', '.join((*_KEY, *_COUNTS))}) "
    f"VALUES (?, ?, ?, {', '.join('?' * len((*_KEY, *_COUNTS)))}) "
    f"ON CONFLICT (issue_repository_id, number, {', '.join(_KEY)}) DO UPDATE SET "
    "repository_id = excluded.repository_id, "
    + ", ".join(f"{name} = excluded.{name}" for name in _COUNTS)
)
# What a row of each group shows, and how the groups are ordered.
_GROUPS: dict[UsageGroup, tuple[str, str]] = {
    "day": ("substr(usage.hour, 1, 10)", "label DESC, slug"),
    "hour": ("usage.hour", "label DESC, slug"),
    "model": ("usage.model", f"slug, sum({_TOKENS}) DESC, label"),
    "role": ("usage.role", f"slug, sum({_TOKENS}) DESC, label"),
    "issue": (
        "origin.owner || '/' || origin.name || '#' || usage.number",
        f"slug, sum({_TOKENS}) DESC, label",
    ),
}


def save(
    connection: sqlite3.Connection,
    issue: tuple[int, int],
    repository: int,
    rows: Iterable[UsageRow],
) -> None:
    """Set the rows of `issue`, its repository's id and its number; keep others."""
    connection.executemany(
        _INSERT,
        [
            (*issue, repository, *(getattr(row, name) for name in (*_KEY, *_COUNTS)))
            for row in rows
        ],
    )


def day_tokens(
    connection: sqlite3.Connection, names: tuple[str, str, str], day: date
) -> int:
    """The tokens of a UTC day of the repository `names` is the host, owner,
    and name of."""
    row = connection.execute(
        f"SELECT coalesce(sum({_TOKENS}), 0) FROM usage "  # noqa: S608
        "JOIN repositories ON repositories.id = usage.repository_id "
        "WHERE repositories.host = ? AND repositories.owner = ? "
        "AND repositories.name = ? AND usage.hour >= ? AND usage.hour < ?",
        (*names, f"{day.isoformat()}T00", f"{day.isoformat()}T24"),
    ).fetchone()
    return int(row[0])


def totals(
    connection: sqlite3.Connection, host: str, first: date, group: UsageGroup
) -> list[UsageTotal]:
    """The usage on `host` from the UTC day `first` on, by repository and group."""
    label, order = _GROUPS[group]
    rows = connection.execute(
        "SELECT repositories.owner || '/' || repositories.name AS slug, "  # noqa: S608
        f"{label} AS label, {', '.join(f'sum(usage.{name})' for name in _COUNTS)} "
        "FROM usage JOIN repositories ON repositories.id = usage.repository_id "
        "JOIN repositories AS origin ON origin.id = usage.issue_repository_id "
        "WHERE repositories.host = ? AND usage.hour >= ? "
        f"GROUP BY repositories.id, label ORDER BY {order}",
        (host, f"{first.isoformat()}T00"),
    ).fetchall()
    return [
        UsageTotal(str(slug), str(name), **dict(zip(_COUNTS, counts, strict=True)))
        for slug, name, *counts in rows
    ]

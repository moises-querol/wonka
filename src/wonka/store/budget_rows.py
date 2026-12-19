"""The SQL of `budgets`: the tokens spent per repository and UTC day."""

from __future__ import annotations

import sqlite3
from datetime import date

from wonka.store.store import DayTokens


def read(connection: sqlite3.Connection, names: tuple[str, str, str], day: date) -> int:
    """The total of the repository `names` is the host, owner, and name of."""
    row = connection.execute(
        "SELECT budgets.tokens FROM budgets "
        "JOIN repositories ON repositories.id = budgets.repository_id "
        "WHERE repositories.host = ? AND repositories.owner = ? "
        "AND repositories.name = ? AND budgets.day = ?",
        (*names, day.isoformat()),
    ).fetchone()
    return 0 if row is None else int(row[0])


def since(connection: sqlite3.Connection, host: str, first: date) -> list[DayTokens]:
    """The totals on `host` from the day `first` on, newest day first."""
    rows = connection.execute(
        "SELECT repositories.owner || '/' || repositories.name AS slug, "
        "budgets.day, budgets.tokens FROM budgets "
        "JOIN repositories ON repositories.id = budgets.repository_id "
        "WHERE repositories.host = ? AND budgets.day >= ? AND budgets.tokens > 0 "
        "ORDER BY budgets.day DESC, slug",
        (host, first.isoformat()),
    ).fetchall()
    return [
        DayTokens(str(slug), date.fromisoformat(day), int(tokens))
        for slug, day, tokens in rows
    ]


def add(
    connection: sqlite3.Connection, repository: int, day: date, tokens: int
) -> None:
    """Add tokens to the total of the repository with the id `repository`."""
    connection.execute(
        "INSERT INTO budgets (repository_id, day, tokens) VALUES (?, ?, ?) "
        "ON CONFLICT (repository_id, day) "
        "DO UPDATE SET tokens = budgets.tokens + excluded.tokens",
        (repository, day.isoformat(), tokens),
    )

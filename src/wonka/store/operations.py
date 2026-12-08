"""The SQL of how Wonka runs: token usage, daily budgets, and model outages.

A run's usage is in its `body`, so the runs are read by `started_at` alone,
never with the rest of their issue's log. `budgets` holds what each
repository's issues spent on a UTC day, and `outages` each model that is out.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from typing import cast

from wonka.store.store import Outage, OutageReason, RunUsage

_SLUG = "repositories.owner || '/' || repositories.name"
_RUNS = (
    f"SELECT substr(runs.started_at, 1, 10), {_SLUG}, runs.body FROM runs "  # noqa: S608
    "JOIN issues ON issues.id = runs.issue_id "
    "JOIN repositories ON repositories.id = issues.repository_id "
    "WHERE repositories.host = ? AND runs.started_at >= ? "
    "ORDER BY runs.started_at, runs.id"
)
_SPEND = (
    f"SELECT {_SLUG}, budgets.tokens FROM budgets "  # noqa: S608
    "JOIN repositories ON repositories.id = budgets.repository_id "
    "WHERE repositories.host = ? AND budgets.day = ? ORDER BY 1"
)
_DAY_TOKENS = (
    "SELECT budgets.tokens FROM budgets "
    "JOIN repositories ON repositories.id = budgets.repository_id "
    "WHERE repositories.host = ? AND repositories.owner = ? "
    "AND repositories.name = ? AND budgets.day = ?"
)
ADD_TOKENS = (
    "INSERT INTO budgets (repository_id, day, tokens) VALUES (?, ?, ?) "
    "ON CONFLICT (repository_id, day) "
    "DO UPDATE SET tokens = budgets.tokens + excluded.tokens"
)


def runs_since(connection: sqlite3.Connection, host: str, day: date) -> list[RunUsage]:
    """The runs of `host`'s repositories started on `day` or later, by start.

    Times are ISO 8601 UTC, so the first ten characters are the day.
    """
    return [
        RunUsage(day=started, slug=slug, body=json.loads(body))
        for started, slug, body in connection.execute(_RUNS, (host, day.isoformat()))
    ]


def day_tokens(
    connection: sqlite3.Connection, names: tuple[str, str, str], day: date
) -> int:
    """The tokens of the repository keyed by `names` on `day`."""
    row = connection.execute(_DAY_TOKENS, (*names, day.isoformat())).fetchone()
    return 0 if row is None else int(row[0])


def spend(connection: sqlite3.Connection, host: str, day: date) -> dict[str, int]:
    """The tokens each of `host`'s repositories spent on `day`, by slug."""
    return {
        slug: int(tokens)
        for slug, tokens in connection.execute(_SPEND, (host, day.isoformat()))
    }


def outages(connection: sqlite3.Connection) -> list[Outage]:
    """Every model that is out, the longest out first."""
    rows = connection.execute(
        "SELECT model, since, reason, detail FROM outages ORDER BY since, model"
    )
    return [
        Outage(model, since, cast(OutageReason, reason), detail)
        for model, since, reason, detail in rows
    ]


def record_outage(connection: sqlite3.Connection, outage: Outage) -> None:
    """Record an outage, unless its model is out already; `detail` is redacted."""
    connection.execute(
        "INSERT INTO outages (model, reason, detail, since) "
        "VALUES (?, ?, ?, ?) ON CONFLICT (model) DO NOTHING",
        (outage.model, outage.reason, outage.detail, outage.since),
    )

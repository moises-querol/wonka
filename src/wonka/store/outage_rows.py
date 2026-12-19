"""The SQL of `outages`: the models whose provider refused, one row each."""

from __future__ import annotations

import sqlite3
from typing import cast

from wonka.redact import redact
from wonka.store.store import Outage, OutageReason


def read(connection: sqlite3.Connection) -> list[Outage]:
    """The outages under way, oldest first."""
    rows = connection.execute(
        "SELECT model, since, reason, detail FROM outages ORDER BY since, model"
    ).fetchall()
    return [
        Outage(model, since, cast(OutageReason, reason), detail)
        for model, since, reason, detail in rows
    ]


def record(connection: sqlite3.Connection, outage: Outage) -> None:
    """Add the outage, unless one of its model is under way."""
    detail = None if outage.detail is None else redact(outage.detail)
    connection.execute(
        "INSERT INTO outages (model, reason, detail, since) "
        "VALUES (?, ?, ?, ?) ON CONFLICT (model) DO NOTHING",
        (outage.model, outage.reason, detail, outage.since),
    )


def end(connection: sqlite3.Connection, model: str) -> None:
    """Delete the model's outage, if any."""
    connection.execute("DELETE FROM outages WHERE model = ?", (model,))

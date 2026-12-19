"""Revision 0012: the hourly usage read from the logs a database holds."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

DatabaseTo = Callable[[Path, str], None]
USAGE = {
    "m": {
        "input_tokens": 100,
        "output_tokens": 10,
        "input_token_details": {"cache_read": 60, "cache_creation": 0},
        "output_token_details": {"reasoning": 4},
    }
}
PLANNING = {
    "model": "openai:m",
    "settings": {"profile": "p", "effort": "high"},
    "started_at": "2026-01-01T23:30:00+00:00",
    "usage": USAGE,
    "requests": [{"input": 100, "seconds": 2.5}, {"failed": "Boom", "seconds": 1.0}],
}
COMMIT = {
    "purpose": "commit",
    "model": "ollama:s",
    "settings": {"profile": "p", "effort": None},
    "started_at": "2026-01-02T00:10:00+00:00",
    "finished_at": "2026-01-02T00:10:03+00:00",
    "usage": USAGE,
}


def test_the_usage_of_every_log_is_kept_per_hour_and_back_per_day(
    tmp_path: Path, database_at: DatabaseTo, database_down_to: DatabaseTo
) -> None:
    path = tmp_path / "wonka.db"
    database_at(path, "0011")
    log = {"repository": "acme/gadgets", "planning": [PLANNING], "status": "planned"}
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO repositories (id, host, owner, name) "
            "VALUES (1, 'github.com', 'acme', 'widgets')"
        )
        connection.execute("INSERT INTO budgets VALUES (1, '2026-01-02', 999999)")
        connection.execute(
            "INSERT INTO issues (id, repository_id, number, log, created_at, "
            "updated_at) VALUES (5, 1, 42, ?, '2026', '2026')",
            (json.dumps(log),),
        )
        connection.execute(
            "INSERT INTO runs (issue_id, run, body) VALUES (5, 1, ?)",
            (json.dumps({"model_calls": [COMMIT]}),),
        )

    database_at(path, "0012")

    with closing(sqlite3.connect(path)) as connection:
        rows = connection.execute(
            "SELECT origin.name, number, changed.name, hour, role, model, effort, "
            "requests, failed, seconds, input, output, reasoning, cache_read, "
            "cache_write FROM usage "
            "JOIN repositories AS origin ON origin.id = issue_repository_id "
            "JOIN repositories AS changed ON changed.id = repository_id ORDER BY hour"
        ).fetchall()
    issue = ("widgets", 42, "gadgets")
    tokens = (40, 10, 4, 60, 0)
    assert rows == [
        (*issue, "2026-01-01T23", "plan", "openai:m", "high", 1, 1, 3.5, *tokens),
        (*issue, "2026-01-02T00", "commit", "ollama:s", "", 1, 0, 3.0, *tokens),
    ]

    database_down_to(path, "0011")

    with closing(sqlite3.connect(path)) as connection:
        days = connection.execute("SELECT day, tokens FROM budgets ORDER BY day")
        assert days.fetchall() == [("2026-01-01", 110), ("2026-01-02", 110)]

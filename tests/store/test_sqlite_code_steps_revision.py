"""Revision 0015: the code steps of every log move to `code_steps`, and back."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

DatabaseTo = Callable[[Path, str], None]
STEP = {
    "step": "install",
    "command": ["make", "install"],
    "image": "python:3.13",
    "exit_code": 0,
    "timed_out": False,
    "output_tail": "",
    "started_at": "2026-01-01T00:00:00+00:00",
    "finished_at": "2026-01-01T00:01:00+00:00",
}
FAILED = {
    "step": "program",
    "command": ["pytest"],
    "image": "python:3.13",
    "exit_code": None,
    "timed_out": True,
    "output_tail": "slow\n",
    "error": "timed out",
    "started_at": "2026-01-01T00:02:00+00:00",
}
# Rows of the statistics tables, which no revision may change.
USAGE = (1, 42, "2026-01-01T00", "plan", "m", "", 1, 2.5, 1, 0, 10, 1, 0, 0, 0)
HISTORY = (
    *(1, 42, "m", 100, "merged", "small", "small", "python", 1, 60, 1, 7),
    *("2026-01-01", "2026-01-01", "2026-01-01", "2026-01-02", "2026-01-02"),
)


def _seed(path: Path, logs: dict[int, dict[str, object] | None]) -> None:
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO repositories (id, host, owner, name) "
            "VALUES (1, 'github.com', 'acme', 'widgets')"
        )
        for number, log in logs.items():
            connection.execute(
                "INSERT INTO issues (id, repository_id, number, log, created_at, "
                "updated_at) VALUES (?, 1, ?, ?, '2026', '2026')",
                (number, number, None if log is None else json.dumps(log)),
            )
        for table, row in (("usage", USAGE), ("history", HISTORY)):
            marks = ", ".join("?" * len(row))
            connection.execute(f"INSERT INTO {table} VALUES ({marks})", row)  # noqa: S608


def _read(path: Path, query: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(query).fetchall()


def _logs(path: Path) -> dict[int, object]:
    rows = _read(path, "SELECT number, log FROM issues ORDER BY number")
    return {
        int(number): None if text is None else json.loads(str(text))
        for number, text in rows
    }


def test_code_steps_move_to_rows_outside_any_run_and_back_into_the_log(
    tmp_path: Path, database_at: DatabaseTo, database_down_to: DatabaseTo
) -> None:
    path = tmp_path / "wonka.db"
    database_at(path, "0014")
    logs: dict[int, dict[str, object] | None] = {
        42: {"version": 1, "status": "pr_open", "code_steps": [STEP, FAILED]},
        43: {"version": 1, "status": "planned"},
        44: None,
    }
    _seed(path, logs)

    database_at(path, "0015")

    assert _read(
        path,
        "SELECT issue_id, run_id, step, command, exit_code, timed_out, error, "
        "finished_at FROM code_steps ORDER BY id",
    ) == [
        (42, None, "install", '["make", "install"]', 0, 0, None, STEP["finished_at"]),
        (42, None, "program", '["pytest"]', None, 1, "timed out", None),
    ]
    assert _logs(path) == {
        42: {"version": 1, "status": "pr_open"},
        43: logs[43],
        44: None,
    }
    assert _read(path, "SELECT * FROM usage") == [USAGE]
    assert _read(path, "SELECT * FROM history") == [HISTORY]

    database_down_to(path, "0014")

    assert _logs(path) == logs
    assert _read(path, "SELECT * FROM usage") == [USAGE]
    assert _read(path, "SELECT * FROM history") == [HISTORY]


@pytest.mark.parametrize(
    ("steps", "problem"),
    [
        ({"step": "install"}, r"The code steps of acme/widgets#42 are no list"),
        (["install"], r"Code step 1 in the log of acme/widgets#42 is no object"),
        (
            [{**STEP, "extra": 1}],
            r"Code step 1 .* acme/widgets#42 has an unknown 'extra'",
        ),
        ([STEP, {**STEP, "exit_code": "0"}], r"Code step 2 .* has a exit_code of type"),
        ([{"step": "install"}], r"Code step 1 .* acme/widgets#42 has no command"),
    ],
)
def test_a_code_step_that_cannot_move_names_its_issue_and_moves_nothing(
    tmp_path: Path, database_at: DatabaseTo, steps: object, problem: str
) -> None:
    path = tmp_path / "wonka.db"
    database_at(path, "0014")
    _seed(path, {42: {"version": 1, "status": "pr_open", "code_steps": steps}})

    with pytest.raises(ValueError, match=problem):
        database_at(path, "0015")

    assert _read(path, "SELECT version_num FROM alembic_version") == [("0014",)]
    assert _logs(path)[42] == {"version": 1, "status": "pr_open", "code_steps": steps}

"""Revision 0004, which moves every run out of the logs into `runs`."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from typing import cast

import pytest

from wonka.git import IssueReference
from wonka.store import schema
from wonka.store.sqlite import SQLiteStore

Move = Callable[[Path, str], None]


def _run(number: int, **more: object) -> dict[str, object]:
    return {
        "run": number,
        "trigger": "work",
        "started_at": f"2026-01-0{number}T00:00:00+00:00",
        "finished_at": None,
        "outcome": "failed",
        "rounds": [{"round": 1, "input": "go", "tests": None}],
        "model_calls": [],
        **more,
    }


# The logs at 0003 by issue number; None is an empty marker issue.
LOGS: dict[int, dict[str, object] | None] = {
    42: {
        "version": 1,
        "issue": {"title": "Parent"},
        "status": "pr_open",
        "runs": [_run(1), _run(2, outcome="published", ci_failures=["lint"])],
        "branch": "wonka/42",
    },
    43: {"version": 1, "status": "implementing", "runs": [_run(1, outcome=None)]},
    44: {"version": 1, "status": "planned", "runs": []},
    45: None,
}


def _at_0003(path: Path, database_at: Move, logs: Mapping[int, object]) -> None:
    """A database at 0003 holding `logs`, 43 a sub-issue of 42."""
    database_at(path, "0003")
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "INSERT INTO repositories (id, host, owner, name) "
            "VALUES (1, 'github.com', 'acme', 'widgets')"
        )
        connection.executemany(
            "INSERT INTO issues (id, repository_id, number, log, created_at, "
            "updated_at) VALUES (?, 1, ?, ?, 't0', 't1')",
            [
                (number, number, None if log is None else json.dumps(log))
                for number, log in logs.items()
            ],
        )
        connection.execute("UPDATE issues SET parent_id = 42 WHERE number = 43")


def _issues(path: Path) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as connection:
        rows = connection.execute(
            "SELECT number, parent_id, log, created_at, updated_at FROM issues "
            "ORDER BY number"
        ).fetchall()
    return [
        (*row[:2], None if row[2] is None else json.loads(row[2]), *row[3:])
        for row in rows
    ]


def _numbers(log: Mapping[str, object]) -> list[object]:
    """The run numbers of a log, in the order it lists its runs."""
    return [run["run"] for run in cast(list[dict[str, object]], log["runs"])]


def test_the_upgrade_moves_every_run_and_the_store_reads_the_same_logs(
    tmp_path: Path, database_at: Move
) -> None:
    path = tmp_path / "wonka.db"
    _at_0003(path, database_at, LOGS)
    before = _issues(path)

    store = SQLiteStore(path)

    for number, log in LOGS.items():
        read = store.log(IssueReference("acme", "widgets", number))
        assert read == log
        if read is not None and log is not None:
            assert _numbers(read) == _numbers(log)
    assert schema.current(path) == schema.head()
    assert schema.backup_path(path, "0003").exists()
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute(
            "SELECT count(*) FROM issues WHERE json_type(log, '$.runs') IS NOT NULL"
        ).fetchone() == (0,)
        runs = connection.execute(
            "SELECT issue_id, run, trigger, finished_at, outcome FROM runs "
            "ORDER BY issue_id, run"
        ).fetchall()
    assert runs == [
        (42, 1, "work", None, "failed"),
        (42, 2, "work", None, "published"),
        (43, 1, "work", None, None),
    ]
    assert [row[:2] + row[3:] for row in _issues(path)] == [
        row[:2] + row[3:] for row in before
    ]


def test_the_downgrade_puts_the_runs_back_into_the_logs(
    tmp_path: Path, database_at: Move, database_down_to: Move
) -> None:
    path = tmp_path / "wonka.db"
    _at_0003(path, database_at, LOGS)
    before = _issues(path)
    SQLiteStore(path).log(IssueReference("acme", "widgets", 42))

    database_down_to(path, "0003")

    assert _issues(path) == before
    with closing(sqlite3.connect(path)) as connection:
        assert (
            connection.execute(
                "SELECT name FROM sqlite_master WHERE name = 'runs'"
            ).fetchall()
            == []
        )


@pytest.mark.parametrize(
    ("runs", "message"),
    [
        ({"run": 1}, r"The runs of acme/widgets#46 are no list\."),
        (
            [_run(1), {"rounds": []}],
            r"Run 2 in the log of acme/widgets#46 has no integer run\.",
        ),
        (
            [_run(1), _run(True)],
            r"Run 2 in the log of acme/widgets#46 has no integer run\.",
        ),
        ([_run(1), _run(2), _run(1)], r"Run 1 repeats in the log of acme/widgets#46\."),
    ],
)
def test_a_log_that_cannot_move_fails_the_upgrade_and_changes_nothing(
    tmp_path: Path, database_at: Move, runs: object, message: str
) -> None:
    path = tmp_path / "wonka.db"
    _at_0003(path, database_at, {**LOGS, 46: {"version": 1, "runs": runs}})
    before = _issues(path)

    with pytest.raises(ValueError, match=rf"schema revision 0004 .* failed.*{message}"):
        SQLiteStore(path).log(IssueReference("acme", "widgets", 42))

    assert schema.current(path) == "0003"
    assert _issues(path) == before

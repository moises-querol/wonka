"""Revision 0016: each field of every log moves to a column of `issues`, and back."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from wonka.git import IssueReference
from wonka.store import issue_columns
from wonka.store.sqlite import SQLiteStore
from wonka.workspace.log import Log

DatabaseTo = Callable[[Path, str], None]
UPDATED = "2026-01-02T00:00:00+00:00"
# A log with every field a column keeps, as revision 0015 holds it.
LOG: dict[str, object] = {
    "version": 1,
    "repository": "acme/gadgets",
    "status": "pr_open",
    "updated_at": UPDATED,
    "branch": "wonka/42-fix-it",
    "base": "main",
    "base_reported": "Base: develop",
    "plan_sha256": "aa",
    "issue_sha256": "bb",
    "head_commit": "cc",
    "ci_reviewed_commit": "dd",
    "draft_state": "ready",
    "draft_pending": None,
    "squashed": True,
    "merge_refused": False,
    "bot_runs": 3,
    "bot_stop": "announced",
    "status_comment_id": 1234,
    "retry_after_run": 2,
    "cancelled": False,
    "notice": "A notice.",
    "issue_closed": True,
    "history_recorded": False,
    "closed_as_done": "merged elsewhere",
    "fresh_branch": True,
    "repository_file_reported": "ee",
    "issue": {
        "url": "https://github.com/acme/widgets/issues/42",
        "number": 42,
        "title": "Fix it",
    },
    "pull_request": {"number": 7, "url": "https://github.com/acme/gadgets/pull/7"},
    "waiting": {
        "situation": "attention",
        "phase": "Stopped",
        "next_step": "Comment.",
        "since": "2026-01-01T00:00:00+00:00",
    },
    "last_step": {
        "step": "testing",
        "started_at": "2026-01-01T00:00:00+00:00",
        "finished_at": "2026-01-01T00:01:00+00:00",
        "error": "tests failed",
    },
    "reviewed": {"tree": "ff", "plan_sha256": "aa"},
    "measured": {"commit": "cc", "size": "small"},
    "candidates": ["acme/gadgets", "acme/widgets"],
    "criteria": [{"criterion": "It works.", "met": True, "evidence": "tests"}],
    "criteria_conflicts": ["It is fast."],
    "addressed_comments": [
        {"kind": "issue", "id": 1, "updated_at": UPDATED, "action": "addressed"}
    ],
    "commands": [
        {
            "kind": "issue",
            "id": 2,
            "command": "apply",
            "outcome": "done",
            "updated_at": UPDATED,
        }
    ],
    "reacted_mentions": [{"kind": "issue", "id": 3}],
    "planning": [{"model": "m", "tool_calls": [], "usage": {}}],
    "status_labels": ["wk-pr-open"],
    "settings": {"file": None, "values": {}},
    "merge_queue": {"queued": False, "heads": ["cc"], "removals": []},
    "merged": {"commit": "cc"},
    "merged_lessons": [{"kind": "implement", "lesson": "- Always a."}],
    "dependencies": {"approved": []},
    "decisions": [{"package": "left-pad"}],
    "superseded_work": {"branch": "wonka/42-old", "pull_request": {"number": 6}},
    "read_check": {"at": UPDATED},
    "budget_counted": 10,
}
# The fields the revision drops, which the downgrade cannot bring back.
DROPPED = ("read_check", "budget_counted")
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
                "INSERT INTO issues (id, repository_id, number, log, plan, "
                "created_at, updated_at) VALUES (?, 1, ?, ?, ?, '2026-01-01', "
                "'2026-01-03')",
                (
                    number,
                    number,
                    None if log is None else json.dumps(log),
                    None if log is None else '{"preamble": ""}',
                ),
            )
        connection.execute(
            "INSERT INTO runs (issue_id, run, body) VALUES (42, 1, '{}')"
        )
        for table, row in (("usage", USAGE), ("history", HISTORY)):
            marks = ", ".join("?" * len(row))
            connection.execute(f"INSERT INTO {table} VALUES ({marks})", row)  # noqa: S608


def _read(path: Path, query: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(query).fetchall()


def _statistics(path: Path) -> list[list[tuple[Any, ...]]]:
    return [_read(path, f"SELECT * FROM {table}") for table in ("usage", "history")]  # noqa: S608


def test_every_field_moves_to_its_column_and_back_into_the_log(
    tmp_path: Path, database_at: DatabaseTo, database_down_to: DatabaseTo
) -> None:
    path = tmp_path / "wonka.db"
    database_at(path, "0015")
    _seed(path, {42: LOG, 43: None})
    statistics = _statistics(path)

    database_at(path, "0016")

    columns = [str(row[1]) for row in _read(path, "PRAGMA table_info(issues)")]
    assert "log" not in columns
    (row,) = _read(
        path,
        "SELECT code_repository, status, updated_at, squashed, bot_runs, "
        "issue_number, title, last_step_error, measured_size, criteria, plan "
        "FROM issues WHERE number = 42",
    )
    assert row == (
        "acme/gadgets",
        "pr_open",
        UPDATED,
        1,
        3,
        42,
        "Fix it",
        "tests failed",
        "small",
        json.dumps(LOG["criteria"]),
        '{"preamble": ""}',
    )
    assert _read(path, "SELECT status FROM issues WHERE number = 43") == [(None,)]
    read = SQLiteStore(path).log(IssueReference("acme", "widgets", 42))
    kept = {
        key: value
        for key, value in LOG.items()
        if key not in ("version", *DROPPED) and value is not None
    }
    assert read == {**kept, "runs": [{"run": 1}]}
    assert _statistics(path) == statistics

    database_down_to(path, "0015")

    (text,) = _read(path, "SELECT log FROM issues WHERE number = 42")[0]
    assert json.loads(text) == {**kept, "version": 1}
    assert _read(path, "SELECT log, title FROM issues WHERE number = 43") == [
        (None, None)
    ]
    assert _statistics(path) == statistics


def test_a_log_without_its_own_time_keeps_the_row_s(
    tmp_path: Path, database_at: DatabaseTo
) -> None:
    path = tmp_path / "wonka.db"
    database_at(path, "0015")
    _seed(path, {42: {"version": 1, "status": "new"}})

    database_at(path, "0016")

    assert _read(path, "SELECT updated_at FROM issues") == [("2026-01-03",)]


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"note": "x"}, r"The log of acme/widgets#42 has fields no column keeps: note"),
        ({"status": None}, r"The log of acme/widgets#42 has no status"),
        ({"bot_runs": "3"}, r"The bot_runs in the log of acme/widgets#42 is a str"),
        ({"squashed": 1}, r"The squashed in the log of acme/widgets#42 is a int"),
        ({"waiting": "x"}, r"The waiting in the log of acme/widgets#42 is a str"),
        (
            {"issue": {"number": 42, "body": "x"}},
            r"The issue in the log of acme/widgets#42 has keys no column keeps: body",
        ),
        (
            {"pull_request": {"number": True}},
            r"The pull_request.number in the log of acme/widgets#42 is a bool",
        ),
    ],
)
def test_a_log_that_cannot_move_names_its_issue_and_moves_nothing(
    tmp_path: Path, database_at: DatabaseTo, change: dict[str, object], problem: str
) -> None:
    path = tmp_path / "wonka.db"
    database_at(path, "0015")
    log = {**LOG, **change}
    _seed(path, {42: log})

    with pytest.raises(ValueError, match=problem):
        database_at(path, "0016")

    assert _read(path, "SELECT version_num FROM alembic_version") == [("0015",)]
    assert json.loads(_read(path, "SELECT log FROM issues")[0][0]) == log


def test_the_store_refuses_a_field_no_column_keeps(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "wonka.db")
    issue = IssueReference("acme", "widgets", 42)

    with pytest.raises(ValueError, match=r"acme/widgets#42 has fields .*: version"):
        store.save_log(issue, {"status": "new", "version": 1})
    with pytest.raises(ValueError, match=r"acme/widgets#42 has no status"):
        store.save_log(issue, {"branch": "wonka/42"})

    assert store.log(issue) is None


def test_every_field_of_the_log_schema_has_a_column() -> None:
    """A field added to the log needs a column, or no log with it saves."""
    fields = Log.__required_keys__ | Log.__optional_keys__
    kept = (
        {field for field, _, _ in issue_columns.VALUES}
        | {field for field, _ in issue_columns.OBJECTS}
        | set(issue_columns.DOCUMENTS)
        | {issue_columns.UPDATED_AT, "runs"}
    )
    assert fields == kept

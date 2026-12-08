"""An issue's runs, which the SQLite store keeps apart from its log."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from wonka.git import IssueReference
from wonka.store import Lesson
from wonka.store.sqlite import SQLiteStore

ISSUE = IssueReference("acme", "widgets", 42)
CHILD = IssueReference("acme", "widgets", 43)


def _run(number: int, outcome: str | None = None) -> dict[str, object]:
    return {
        "run": number,
        "trigger": "work",
        "started_at": f"2026-01-0{number}T00:00:00+00:00",
        "finished_at": None,
        "outcome": outcome,
        "rounds": [{"round": 1, "input": f"run {number}", "tests": None}],
        "model_calls": [],
    }


def _log(*runs: dict[str, object]) -> dict[str, object]:
    return {"version": 1, "status": "implementing", "runs": list(runs)}


def _stored(path: Path) -> list[tuple[object, ...]]:
    """Each run row with the number of its issue."""
    with closing(sqlite3.connect(path)) as connection:
        return connection.execute(
            "SELECT issues.number, runs.id, runs.run, runs.outcome, runs.body "
            "FROM runs JOIN issues ON issues.id = runs.issue_id "
            "ORDER BY issues.number, runs.run"
        ).fetchall()


def _log_text(path: Path, number: int) -> str:
    with closing(sqlite3.connect(path)) as connection:
        (text,) = connection.execute(
            "SELECT log FROM issues WHERE number = ?", (number,)
        ).fetchone()
    return str(text)


def test_a_log_s_runs_are_rows_and_read_back_in_run_order(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    store = SQLiteStore(path)
    log = _log(_run(2, "failed"), _run(1, "failed"), _run(3))

    store.save_log(ISSUE, log)

    assert '"runs"' not in _log_text(path, 42)
    assert [(row[2], row[3]) for row in _stored(path)] == [
        (1, "failed"),
        (2, "failed"),
        (3, None),
    ]
    assert store.log(ISSUE) == {
        **log,
        "runs": [_run(1, "failed"), _run(2, "failed"), _run(3)],
    }


def test_a_run_reads_back_without_the_keys_it_lacked(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "wonka.db")
    log = _log({"run": 1, "rounds": []}, {"run": 2, "outcome": None})

    store.save_log(ISSUE, log)

    assert store.log(ISSUE) == log


def test_a_save_writes_the_changed_and_new_runs_and_deletes_the_dropped(
    tmp_path: Path,
) -> None:
    path = tmp_path / "wonka.db"
    store = SQLiteStore(path)
    store.save_log(ISSUE, _log(_run(1, "failed"), _run(2, "failed"), _run(3)))
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE writes (kind TEXT, run INTEGER)")
        for kind, row in (("insert", "new"), ("update", "new"), ("delete", "old")):
            connection.execute(
                f"CREATE TRIGGER on_{kind} AFTER {kind.upper()} ON runs BEGIN "  # noqa: S608
                f"INSERT INTO writes VALUES ('{kind}', {row}.run); END"
            )

    store.save_log(ISSUE, _log(_run(1, "failed"), _run(3, "published"), _run(4)))

    with closing(sqlite3.connect(path)) as connection:
        writes = connection.execute("SELECT kind, run FROM writes").fetchall()
    assert sorted(writes) == [("delete", 2), ("insert", 4), ("update", 3)]
    assert store.log(ISSUE) == _log(_run(1, "failed"), _run(3, "published"), _run(4))


def test_a_log_started_again_deletes_every_earlier_run(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    store = SQLiteStore(path)
    store.save_log(ISSUE, _log(_run(1), _run(2)))

    store.save_log(ISSUE, _log())

    assert _stored(path) == []
    assert store.log(ISSUE) == _log()


@pytest.mark.parametrize(
    ("runs", "message"),
    [
        ({"run": 1}, r"The runs of acme/widgets#42 are no list\."),
        ([{"run": "1"}], r"Run 1 in the log of acme/widgets#42 has no integer run\."),
        ([{"run": 1}, {"run": 1}], r"Run 1 repeats in the log of acme/widgets#42\."),
    ],
)
def test_a_log_whose_runs_cannot_be_kept_is_refused(
    tmp_path: Path, runs: object, message: str
) -> None:
    store = SQLiteStore(tmp_path / "wonka.db")
    store.save_log(ISSUE, _log(_run(1)))

    with pytest.raises(ValueError, match=message):
        store.save_log(ISSUE, {"status": "new", "runs": runs})

    assert store.log(ISSUE) == _log(_run(1))


def test_forgetting_an_issue_deletes_its_runs_and_its_sub_issues(
    tmp_path: Path,
) -> None:
    """The issue's row stays for the lesson naming it, but not its runs."""
    path = tmp_path / "wonka.db"
    store = SQLiteStore(path)
    other = IssueReference("acme", "widgets", 7)
    store.save_log(ISSUE, _log(_run(1), _run(2)))
    store.add_lessons(
        "acme/widgets", "implement", lambda _: [Lesson("- Always.", "learned", ISSUE)]
    )
    store.save_log(CHILD, _log(_run(1)))
    store.set_parent(CHILD, ISSUE)
    store.save_log(other, _log(_run(1)))

    store.forget(ISSUE)

    assert [row[0] for row in _stored(path)] == [7]
    assert store.log(ISSUE) is None
    assert store.log(CHILD) is None
    assert store.log(other) == _log(_run(1))

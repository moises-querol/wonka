"""The processes that ran an issue's code, which the store keeps out of its log."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from wonka.git import IssueReference
from wonka.store import Lesson
from wonka.store.sqlite import SQLiteStore

ISSUE = IssueReference("acme", "widgets", 42)
OTHER = IssueReference("acme", "widgets", 43)
STARTED = "2026-01-01T00:00:00+00:00"
FINISHED = "2026-01-01T00:01:00+00:00"


def _step(name: str = "install") -> dict[str, object]:
    return {
        "step": name,
        "command": ["make", name],
        "image": "python:3.13",
        "exit_code": None,
        "timed_out": False,
        "output_tail": "",
        "started_at": STARTED,
    }


def _run(number: int, finished: str | None = None) -> dict[str, object]:
    return {
        "run": number,
        "trigger": "work",
        "started_at": STARTED,
        "finished_at": finished,
        "outcome": None,
        "rounds": [],
        "model_calls": [],
    }


def _store(path: Path, *runs: dict[str, object]) -> SQLiteStore:
    store = SQLiteStore(path)
    store.save_log(ISSUE, {"status": "implementing", "runs": list(runs)})
    return store


def _count(path: Path) -> int:
    with closing(sqlite3.connect(path)) as connection:
        return int(connection.execute("SELECT COUNT(*) FROM code_steps").fetchone()[0])


def test_a_step_is_added_as_it_starts_and_updated_as_it_ends(tmp_path: Path) -> None:
    store = _store(tmp_path / "wonka.db")
    step = _step()

    step_id = store.add_code_step(ISSUE, step, None)

    assert store.code_steps(ISSUE) == [(None, step)]
    ended = step | {"exit_code": 2, "output_tail": "broke\n", "finished_at": FINISHED}
    store.update_code_step(ISSUE, step_id, ended)
    assert store.code_steps(ISSUE) == [(None, ended)]


def test_a_step_in_a_run_names_the_run_and_one_outside_names_none(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path / "wonka.db", _run(1, FINISHED), _run(2))

    store.add_code_step(ISSUE, _step("install"), None)
    store.add_code_step(ISSUE, _step("program"), 2)

    assert [(run, step["step"]) for run, step in store.code_steps(ISSUE)] == [
        (None, "install"),
        (2, "program"),
    ]


def test_a_step_keeps_an_error_and_a_timeout(tmp_path: Path) -> None:
    store = _store(tmp_path / "wonka.db")
    step = _step()
    step_id = store.add_code_step(ISSUE, step, None)

    ended = step | {"timed_out": True, "error": "no image", "finished_at": FINISHED}
    store.update_code_step(ISSUE, step_id, ended)

    assert store.code_steps(ISSUE) == [(None, ended)]


def test_a_step_under_a_run_the_store_lacks_names_the_issue_and_run(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path / "wonka.db", _run(1))

    with pytest.raises(ValueError, match=r"acme/widgets#42 has no run 3"):
        store.add_code_step(ISSUE, _step(), 3)


def test_updating_another_issue_s_step_names_it(tmp_path: Path) -> None:
    store = _store(tmp_path / "wonka.db")
    store.save_log(OTHER, {"status": "implementing"})
    step_id = store.add_code_step(ISSUE, _step(), None)

    with pytest.raises(
        ValueError, match=rf"acme/widgets#43 has no code step {step_id}"
    ):
        store.update_code_step(OTHER, step_id, _step())


def test_the_log_neither_holds_nor_returns_code_steps(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    store = _store(path, _run(1))
    store.add_code_step(ISSUE, _step(), 1)
    log = store.log(ISSUE)
    assert log is not None

    store.save_log(ISSUE, log)

    assert "code_steps" not in log
    assert len(store.code_steps(ISSUE)) == 1


def test_forgetting_an_issue_deletes_its_code_steps_even_when_its_row_stays(
    tmp_path: Path,
) -> None:
    path = tmp_path / "wonka.db"
    store = _store(path, _run(1))
    store.add_lessons(
        "acme/widgets",
        "implement",
        lambda _: [Lesson("- Always a.", "learned", ISSUE, "https://example.com/1")],
    )
    store.add_code_step(ISSUE, _step(), 1)
    store.add_code_step(ISSUE, _step(), None)

    store.forget(ISSUE)

    assert _count(path) == 0
    assert store.code_steps(ISSUE) == []


def test_dropping_a_run_from_the_log_deletes_its_code_steps(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    store = _store(path, _run(1))
    store.add_code_step(ISSUE, _step("program"), 1)
    store.add_code_step(ISSUE, _step("install"), None)

    store.save_log(ISSUE, {"status": "implementing", "runs": []})

    assert [step["step"] for _, step in store.code_steps(ISSUE)] == ["install"]


@pytest.mark.parametrize(
    ("statement", "index"),
    [
        ("DELETE FROM code_steps WHERE issue_id = 1", "code_steps_by_issue"),
        ("DELETE FROM code_steps WHERE run_id = 1", "code_steps_by_run"),
    ],
)
def test_deleting_an_issue_s_or_a_run_s_steps_reads_an_index(
    tmp_path: Path, statement: str, index: str
) -> None:
    path = tmp_path / "wonka.db"
    _store(path)
    with closing(sqlite3.connect(path)) as connection:
        plan = connection.execute(f"EXPLAIN QUERY PLAN {statement}").fetchall()

    assert any(index in str(row[-1]) for row in plan), plan

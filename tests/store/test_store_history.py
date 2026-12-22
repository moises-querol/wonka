from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import stored_history

from wonka.git import IssueReference
from wonka.store import HistoryKey, HistoryRow, MergedRow, Store, history_rows
from wonka.store.sqlite import SQLiteStore

ROW = HistoryRow(
    slug="acme/widgets",
    number=7,
    model="anthropic:claude",
    tokens=3_000_000,
    outcome="merged",
    planned_size="M",
    measured_size="L",
    toolchains=("node", "python"),
    runs=2,
    working_seconds=1_200,
    review_rounds=1,
    pull_request=12,
    issue_opened_at="2026-01-01T00:00:00+00:00",
    started_at="2026-01-02T00:00:00+00:00",
    pull_request_opened_at="2026-01-02T00:20:00+00:00",
    ended_at="2026-01-03T00:00:00+00:00",
)


def test_a_new_store_has_no_history(store: Store) -> None:
    assert stored_history(store, "acme") == []


def test_a_row_reads_back_with_every_field(store: Store) -> None:
    bare = HistoryRow("acme/widgets", 8, "openai:gpt", 10, "closed")

    store.add_history([ROW, bare])

    assert stored_history(store, "acme") == [ROW, bare]


def test_history_lists_every_repository_of_the_owner_only(store: Store) -> None:
    gadgets = HistoryRow("acme/gadgets", 1, "openai:gpt", 5, "merged")
    other = HistoryRow("other/widgets", 1, "openai:gpt", 5, "merged")
    second_model = HistoryRow("acme/widgets", 7, "openai:gpt", 9, "merged")

    store.add_history([ROW, other, second_model, gadgets])

    assert stored_history(store, "acme") == [gadgets, ROW, second_model]
    assert stored_history(store, "other") == [other]


def test_adding_a_row_again_replaces_it(store: Store) -> None:
    store.add_history([ROW])
    newer = HistoryRow("acme/widgets", 7, "anthropic:claude", 4, "closed")

    store.add_history([newer])

    assert stored_history(store, "acme") == [newer]


def test_history_outlives_forgetting_the_issue(store: Store) -> None:
    issue = IssueReference("acme", "widgets", 7)
    store.save_log(issue, {"status": "merged"})
    store.add_history([ROW])

    store.forget(issue)

    assert store.log(issue) is None
    assert stored_history(store, "acme") == [ROW]


def test_a_negative_count_is_refused_naming_the_issue_and_model(
    store: Store,
) -> None:
    broken = HistoryRow("acme/widgets", 9, "openai:gpt", -1, "merged")

    with pytest.raises(ValueError, match=r"acme/widgets#9 for openai:gpt"):
        store.add_history([ROW, broken])

    assert stored_history(store, "acme") == []


def test_a_repository_reads_every_row_of_its_finished_issues(store: Store) -> None:
    closed = HistoryRow("acme/widgets", 3, "openai:gpt", 10, "closed")
    second_model = HistoryRow("acme/widgets", 7, "openai:gpt", 9, "merged")
    other = HistoryRow("acme/gadgets", 1, "openai:gpt", 5, "merged")
    store.add_history([ROW, other, second_model, closed])

    assert store.history("acme/widgets") == [closed, ROW, second_model]
    assert store.history("acme/missing") == []


KEY = HistoryKey("M", "anthropic:claude", "python")


def _merged(row: HistoryRow) -> MergedRow:
    return MergedRow(row.tokens, row.working_seconds, row.started_at, row.ended_at)


def _ended(row: HistoryRow, number: int, day: int, **fields: object) -> HistoryRow:
    return replace(
        row, number=number, ended_at=f"2026-02-{day:02}T00:00:00+00:00", **fields
    )


def test_a_project_reads_its_newest_merged_rows_of_one_key(store: Store) -> None:
    rows = [_ended(ROW, number, number) for number in range(1, 6)]
    others = [
        _ended(ROW, 10, 20, outcome="closed"),
        _ended(ROW, 11, 21, model="openai:gpt"),
        _ended(ROW, 12, 22, planned_size="L"),
        _ended(ROW, 13, 23, toolchains=("go",)),
        _ended(ROW, 14, 24, toolchains=("pythonx",)),
        _ended(ROW, 15, 25, toolchains=()),
        _ended(ROW, 16, 26, slug="acme/gadgets"),
    ]
    store.add_history([*rows, *others])

    found = store.project_history("acme/widgets", KEY, 3)

    assert found == [_merged(row) for row in reversed(rows[2:])]
    assert store.project_history("acme/missing", KEY, 3) == []


def test_a_toolchain_counts_among_the_issues_others(store: Store) -> None:
    rows = [
        _ended(ROW, 1, 1, toolchains=("go", "python")),
        _ended(ROW, 2, 2, toolchains=("python", "rust")),
        _ended(ROW, 3, 3, toolchains=("a_python",)),
    ]
    store.add_history(rows)

    found = store.project_history("acme/widgets", KEY, 10)

    assert found == [_merged(rows[1]), _merged(rows[0])]


def test_an_owner_reads_the_newest_merged_rows_of_all_its_repositories(
    store: Store,
) -> None:
    widgets = _ended(ROW, 1, 3)
    gadgets = _ended(ROW, 1, 4, slug="acme/gadgets", tokens=5)
    oldest = _ended(ROW, 2, 1, slug="acme/gadgets", tokens=6)
    other = _ended(ROW, 1, 9, slug="other/widgets", tokens=7)
    store.add_history([widgets, gadgets, oldest, other])

    assert store.owner_history("acme", KEY, 2) == [_merged(gadgets), _merged(widgets)]
    assert store.owner_history("other", KEY, 5) == [_merged(other)]
    assert store.owner_history("nobody", KEY, 5) == []


@pytest.mark.parametrize(
    ("query", "names", "search"),
    [
        (
            history_rows.PROJECT,
            ("github.com", "acme", "widgets"),
            "history_by_repository (repository_id=? AND model=? AND planned_size=?)",
        ),
        (
            history_rows.OWNER,
            ("github.com", "acme"),
            "history_by_model (model=? AND planned_size=?)",
        ),
    ],
)
def test_a_read_walks_its_index_in_order_and_sorts_nothing(
    tmp_path: Path, query: str, names: tuple[str, ...], search: str
) -> None:
    store = SQLiteStore(tmp_path / "wonka.db")
    store.add_history([ROW])

    with closing(sqlite3.connect(store.path)) as connection:
        plan = [
            str(row[3])
            for row in connection.execute(
                f"EXPLAIN QUERY PLAN {query}",
                (*names, KEY.model, KEY.size, KEY.toolchain, 10),
            )
        ]

    assert f"SEARCH history USING INDEX {search}" in plan, plan
    assert not any("TEMP B-TREE" in step for step in plan), plan


@pytest.mark.parametrize(
    ("query", "names"),
    [
        (history_rows.PROJECT, ("github.com", "acme", "widgets")),
        (history_rows.OWNER, ("github.com", "acme")),
    ],
)
def test_a_key_without_merged_rows_reads_none_of_its_closed_ones(
    tmp_path: Path, query: str, names: tuple[str, ...]
) -> None:
    store = SQLiteStore(tmp_path / "wonka.db")
    store.add_history(
        [
            _ended(ROW, number, 1 + number % 28, outcome="closed")
            for number in range(2000)
        ]
    )
    steps: list[int] = []

    with closing(sqlite3.connect(store.path)) as connection:
        connection.set_progress_handler(lambda: steps.append(1) and 0, 100)
        rows = connection.execute(
            query, (*names, KEY.model, KEY.size, KEY.toolchain, 10)
        ).fetchall()

    assert rows == []
    # Walking the 2,000 closed rows takes hundreds of steps of 100.
    assert len(steps) < 10, len(steps)

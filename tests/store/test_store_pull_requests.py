"""What the store keeps of each issue's pull request, and the summaries of it."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest

from wonka.git import IssueReference
from wonka.store import PullRequestCondition, RecordedPullRequest, Store, SummaryFilter
from wonka.store import sqlite as sqlite_store
from wonka.store.sqlite import SQLiteStore

DAY = "2026-12-08"
ISSUE = IssueReference("acme", "widgets", 7)


def _at(time: str) -> str:
    return f"{DAY}T{time}:00+00:00"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Set the time the store records as `T<HH:MM>` of `DAY`."""
    return lambda time: monkeypatch.setattr(sqlite_store, "_now", lambda: _at(time))


def _save(store: Store, issue: IssueReference, pull_request: int | None) -> None:
    log: dict[str, object] = {"version": 1, "status": "pr_open", "issue": {}}
    if pull_request is not None:
        log["pull_request"] = {"number": pull_request, "url": "u"}
    store.save_log(issue, log)


def _set(**values: object) -> Callable[[PullRequestCondition], PullRequestCondition]:
    return lambda condition: condition.learned(_at("09:00"), **values)  # type: ignore[arg-type]


def test_a_condition_is_kept_with_when_each_value_changed(store: Store) -> None:
    _save(store, ISSUE, 12)

    store.learn_pull_request(ISSUE, 12, _set(checks="failing", review="approved"))
    kept = store.learn_pull_request(
        ISSUE,
        None,
        lambda condition: condition.learned(
            _at("10:00"), checks="failing", mergeable="conflict"
        ),
    )

    assert kept == store.pull_request_condition(ISSUE)
    assert kept == PullRequestCondition(
        checks="failing",
        checks_at=_at("09:00"),
        review="approved",
        review_at=_at("09:00"),
        mergeable="conflict",
        mergeable_at=_at("10:00"),
    )


@pytest.mark.parametrize(
    ("pull_request", "number"), [(None, None), (12, 13)], ids=["none", "another"]
)
def test_an_issue_without_that_pull_request_learns_nothing(
    store: Store, pull_request: int | None, number: int | None
) -> None:
    _save(store, ISSUE, pull_request)

    assert store.learn_pull_request(ISSUE, number, _set(checks="passing")) is None
    assert store.pull_request_condition(ISSUE) is None


def test_an_issue_not_in_the_store_learns_nothing(store: Store) -> None:
    assert store.learn_pull_request(ISSUE, None, _set(checks="passing")) is None
    assert store.pull_request_condition(ISSUE) is None
    assert store.issues() == []


def test_a_new_pull_request_starts_from_nothing(store: Store) -> None:
    _save(store, ISSUE, 12)
    store.learn_pull_request(ISSUE, 12, _set(checks="failing"))

    _save(store, ISSUE, 13)

    assert store.pull_request_condition(ISSUE) is None
    seen: list[PullRequestCondition] = []

    def change(condition: PullRequestCondition) -> PullRequestCondition:
        seen.append(condition)
        return condition.learned(_at("11:00"), review="none")

    store.learn_pull_request(ISSUE, 13, change)
    assert seen == [PullRequestCondition()]
    assert store.pull_request_condition(ISSUE) == PullRequestCondition(
        review="none", review_at=_at("11:00")
    )


def test_a_value_of_no_kind_is_refused_naming_the_issue(store: Store) -> None:
    _save(store, ISSUE, 12)

    with pytest.raises(ValueError, match=r"acme/widgets#7: no pull request checks"):
        store.learn_pull_request(
            ISSUE,
            12,
            lambda condition: PullRequestCondition(checks="green"),  # type: ignore[arg-type]
        )
    assert store.pull_request_condition(ISSUE) is None


def test_forgetting_an_issue_drops_its_condition(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    store = SQLiteStore(path)
    _save(store, ISSUE, 12)
    store.learn_pull_request(ISSUE, 12, _set(checks="passing"))

    store.forget(ISSUE)
    _save(store, ISSUE, 12)

    assert store.pull_request_condition(ISSUE) is None
    with closing(sqlite3.connect(path)) as connection:
        assert connection.execute("SELECT * FROM pull_requests").fetchall() == []


def test_deleting_an_issue_row_cascades_to_its_condition(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    store = SQLiteStore(path)
    _save(store, ISSUE, 12)
    store.learn_pull_request(ISSUE, 12, _set(checks="passing"))

    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("DELETE FROM runs")
        connection.execute("DELETE FROM issues")
        assert connection.execute("SELECT * FROM pull_requests").fetchall() == []


@pytest.fixture
def conditions(store: Store, clock: Callable[[str], None]) -> Store:
    """Five issues saved at 10:00; four with conditions learned at 10:05."""
    clock("10:00")
    for number in range(1, 6):
        _save(store, IssueReference("acme", "widgets", number), 100 + number)
    clock("10:05")
    for number, values in (
        (1, {"checks": "failing"}),
        (2, {"checks": "passing", "review": "changes_requested"}),
        (3, {"checks": "passing", "review": "approved", "mergeable": "conflict"}),
        (4, {"checks": "passing", "review": "approved", "mergeable": "clean"}),
    ):
        store.learn_pull_request(
            IssueReference("acme", "widgets", number), None, _set(**values)
        )
    return store


def _numbers(store: Store, where: SummaryFilter) -> list[int]:
    return sorted(summary.number for summary in store.summaries(where).summaries)


@pytest.mark.parametrize(
    ("where", "numbers"),
    [
        (SummaryFilter(checks=frozenset({"failing"})), [1]),
        (SummaryFilter(checks=frozenset({"failing", "pending"})), [1]),
        (SummaryFilter(review=frozenset({"changes_requested"})), [2]),
        (SummaryFilter(mergeable=frozenset({"conflict"})), [3]),
        (
            SummaryFilter(
                checks=frozenset({"passing"}),
                review=frozenset({"approved"}),
                mergeable=frozenset({"clean"}),
            ),
            [4],
        ),
        (SummaryFilter(), [1, 2, 3, 4, 5]),
    ],
)
def test_summaries_filter_by_the_condition(
    conditions: Store, where: SummaryFilter, numbers: list[int]
) -> None:
    assert _numbers(conditions, where) == numbers


def test_a_summary_holds_its_condition(conditions: Store) -> None:
    rows = {
        summary.number: summary.condition
        for summary in conditions.summaries(sort="number").summaries
    }

    assert rows[5] is None
    assert rows[2] == PullRequestCondition(
        checks="passing",
        checks_at=_at("09:00"),
        review="changes_requested",
        review_at=_at("09:00"),
    )


def test_counts_use_the_condition(conditions: Store) -> None:
    [row] = conditions.count_summaries(
        {
            "failing": SummaryFilter(checks=frozenset({"failing"})),
            "conflicts": SummaryFilter(mergeable=frozenset({"conflict"})),
        }
    )

    assert row.counts == {"failing": 1, "conflicts": 1}


def test_updated_since_matches_a_condition_learned_since(conditions: Store) -> None:
    since = datetime.fromisoformat(_at("10:03"))

    assert _numbers(conditions, SummaryFilter(updated_since=since)) == [1, 2, 3, 4]


def test_paging_by_cursor_reads_past_the_condition(conditions: Store) -> None:
    first = conditions.summaries(sort="number", descending=False, limit=2)
    second = conditions.summaries(
        sort="number", descending=False, cursor=first.cursor, limit=2
    )

    assert [summary.number for summary in second.summaries] == [3, 4]


def test_the_unfinished_pull_requests_are_those_recorded_without_an_ending(
    store: Store,
) -> None:
    gadget = IssueReference("acme", "gadgets", 3)
    store.save_log(
        gadget,
        {
            "repository": "acme/widgets",
            "status": "pr_open",
            "pull_request": {"number": 9},
        },
    )
    _save(store, ISSUE, 12)
    _save(store, IssueReference("acme", "widgets", 8), None)
    for number, status in ((5, "merged"), (6, "closed")):
        store.save_log(
            IssueReference("acme", "widgets", number),
            {"status": status, "pull_request": {"number": number}},
        )
    store.save_plan(IssueReference("acme", "widgets", 1), "## Summary\n")

    assert store.unfinished_pull_requests() == [
        RecordedPullRequest(gadget, "acme/widgets", 9),
        RecordedPullRequest(ISSUE, "acme/widgets", 12),
    ]


def test_a_reopened_pull_request_is_unfinished_again(store: Store) -> None:
    log = {
        "repository": "acme/widgets",
        "status": "closed",
        "pull_request": {"number": 12},
    }
    store.save_log(ISSUE, log)
    assert store.unfinished_pull_requests() == []

    store.save_log(ISSUE, {**log, "status": "pr_open"})

    assert [found.number for found in store.unfinished_pull_requests()] == [12]


def test_the_unfinished_pull_requests_are_read_through_their_index(
    tmp_path: Path,
) -> None:
    store = SQLiteStore(tmp_path / "wonka.db")
    _save(store, ISSUE, 12)

    with closing(sqlite3.connect(store.path)) as connection:
        plan = connection.execute(
            f"EXPLAIN QUERY PLAN {sqlite_store.pull_requests.UNFINISHED}",
            ("github.com",),
        ).fetchall()

    assert any("issues_unfinished" in str(row) for row in plan), plan

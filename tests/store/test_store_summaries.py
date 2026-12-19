"""Issue summaries: pages with filters, orders and cursors, and counts."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

import pytest

from wonka.git import GitHubHost, IssueReference
from wonka.store import IssueSummary, RunSummary, Store, SummaryFilter, SummarySort
from wonka.store import sqlite as sqlite_store
from wonka.store.sqlite import SQLiteStore

Clock = Callable[[str], None]
DAY = "2026-12-08"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Set the time the store records as `T<HH:MM>` of `DAY`."""

    def at(time: str) -> None:
        monkeypatch.setattr(sqlite_store, "_now", lambda: f"{DAY}T{time}:00+00:00")

    return at


def _at(time: str) -> datetime:
    return datetime.fromisoformat(f"{DAY}T{time}:00+00:00")


def _save(
    store: Store,
    clock: Clock,
    slug: str,
    number: int,
    time: str,
    status: str,
    **fields: object,
) -> None:
    clock(time)
    owner, name = slug.split("/")
    log: dict[str, object] = {
        "version": 1,
        "status": status,
        "issue": {"title": f"Issue {number}"},
        **fields,
    }
    store.save_log(IssueReference(owner, name, number), log)


def _numbers(store: Store, where: SummaryFilter, **order: object) -> list[int]:
    return [
        summary.number
        for summary in store.summaries(where, limit=500, **order).summaries  # type: ignore[arg-type]
    ]


@pytest.fixture
def filled(store: Store, clock: Clock) -> Store:
    """Six issues of two repositories saved at 10:00, 10:01, ... in order."""
    _save(store, clock, "acme/widgets", 1, "10:00", "new")
    _save(store, clock, "acme/widgets", 2, "10:01", "failed")
    _save(
        store,
        clock,
        "acme/widgets",
        3,
        "10:02",
        "implementing",
        waiting={"situation": "attention"},
    )
    _save(
        store,
        clock,
        "acme/widgets",
        4,
        "10:03",
        "pr_open",
        pull_request={"number": 9, "url": "u"},
    )
    _save(
        store,
        clock,
        "acme/gadgets",
        5,
        "10:04",
        "merged",
        pull_request={"number": 10, "url": "u"},
        issue={"title": "Fix 100% of the_bugs"},
    )
    _save(store, clock, "acme/gadgets", 6, "10:05", "implementing")
    return store


def test_a_page_holds_each_issue_s_columns_and_latest_run(
    store: Store, clock: Clock
) -> None:
    _save(
        store,
        clock,
        "acme/widgets",
        7,
        "09:00",
        "pr_open",
        pull_request={"number": 12, "url": "u"},
        runs=[
            {"run": 1, "trigger": "new", "outcome": "stalled", "rounds": []},
            {
                "run": 2,
                "trigger": "review",
                "started_at": "s",
                "finished_at": "f",
                "outcome": "published",
                "rounds": [],
            },
        ],
    )
    clock("09:30")
    store.save_plan(IssueReference("acme", "widgets", 8), "# Plan\n")

    page = store.summaries()

    assert page.cursor is None
    assert page.summaries == [
        IssueSummary(
            slug="acme/widgets",
            number=8,
            title=None,
            status=None,
            pull_request=None,
            waiting=None,
            created_at=f"{DAY}T09:30:00+00:00",
            updated_at=f"{DAY}T09:30:00+00:00",
            finished_at=None,
        ),
        IssueSummary(
            slug="acme/widgets",
            number=7,
            title="Issue 7",
            status="pr_open",
            pull_request=12,
            waiting=None,
            created_at=f"{DAY}T09:00:00+00:00",
            updated_at=f"{DAY}T09:00:00+00:00",
            finished_at=None,
            runs=2,
            last_run=RunSummary(
                run=2,
                trigger="review",
                started_at="s",
                finished_at="f",
                outcome="published",
            ),
        ),
    ]


def test_an_issue_kept_only_as_a_marker_is_left_out(store: Store) -> None:
    store.set_parent(
        IssueReference("acme", "widgets", 2), IssueReference("acme", "widgets", 1)
    )

    assert store.summaries().summaries == []
    assert store.count_summaries({}) == []


@pytest.mark.parametrize(
    ("where", "numbers"),
    [
        (SummaryFilter(), [6, 5, 4, 3, 2, 1]),
        (SummaryFilter(repository="acme/gadgets"), [6, 5]),
        (SummaryFilter(statuses=frozenset({"failed", "new"})), [2, 1]),
        (SummaryFilter(not_statuses=frozenset({"new", "failed", "merged"})), [6, 4, 3]),
        (SummaryFilter(finished=True), [5]),
        (SummaryFilter(finished=False), [6, 4, 3, 2, 1]),
        (SummaryFilter(waiting=True), [3]),
        (SummaryFilter(pull_request=True, finished=False), [4]),
        (SummaryFilter(title="ISSUE 3"), [3]),
        (SummaryFilter(title="100%"), [5]),
        (SummaryFilter(title="1_0"), []),
        (SummaryFilter(title="the_b"), [5]),
        (SummaryFilter(updated_since=_at("10:03")), [6, 5, 4]),
        (SummaryFilter(updated_before=_at("10:02")), [2, 1]),
        (
            SummaryFilter(statuses=frozenset({"merged"}), finished_since=_at("10:04")),
            [5],
        ),
        (
            SummaryFilter(statuses=frozenset({"merged"}), finished_since=_at("10:05")),
            [],
        ),
    ],
)
def test_a_filter_keeps_the_issues_it_matches(
    filled: Store, where: SummaryFilter, numbers: list[int]
) -> None:
    assert _numbers(filled, where) == numbers


def test_a_time_in_another_zone_compares_as_the_same_moment(filled: Store) -> None:
    since = datetime.fromisoformat("2026-12-08T12:03:00+02:00")

    assert _numbers(filled, SummaryFilter(updated_since=since)) == [6, 5, 4]


@pytest.mark.parametrize(
    ("sort", "descending", "numbers"),
    [
        ("updated", True, [6, 5, 4, 3, 2, 1]),
        ("updated", False, [1, 2, 3, 4, 5, 6]),
        ("created", False, [1, 2, 3, 4, 5, 6]),
        ("number", True, [6, 5, 4, 3, 2, 1]),
        ("title", False, [5, 1, 2, 3, 4, 6]),
        ("status", False, [2, 3, 6, 5, 1, 4]),
        ("repository", False, [5, 6, 1, 2, 3, 4]),
        ("repository", True, [4, 3, 2, 1, 6, 5]),
    ],
)
def test_every_order_pages_through_every_issue_once(
    filled: Store, sort: SummarySort, descending: bool, numbers: list[int]
) -> None:
    seen: list[int] = []
    cursor = None
    for _ in range(4):
        page = filled.summaries(
            sort=sort, descending=descending, cursor=cursor, limit=2
        )
        seen.extend(summary.number for summary in page.summaries)
        cursor = page.cursor
        if cursor is None:
            break

    assert seen == numbers
    assert _numbers(filled, SummaryFilter(), sort=sort, descending=descending) == (
        numbers
    )


def test_a_cursor_resumes_after_its_row_though_rows_tie(
    store: Store, clock: Clock
) -> None:
    for number in range(1, 6):
        _save(store, clock, "acme/widgets", number, "10:00", "new")

    first = store.summaries(limit=3)
    second = store.summaries(cursor=first.cursor, limit=3)

    assert [summary.number for summary in first.summaries] == [5, 4, 3]
    assert [summary.number for summary in second.summaries] == [2, 1]
    assert second.cursor is None


def test_a_cursor_keeps_its_place_when_earlier_rows_change(
    filled: Store, clock: Clock
) -> None:
    first = filled.summaries(sort="number", descending=False, limit=3)
    _save(filled, clock, "acme/widgets", 1, "11:00", "planned")

    second = filled.summaries(
        sort="number", descending=False, cursor=first.cursor, limit=3
    )

    assert [summary.number for summary in second.summaries] == [4, 5, 6]


def test_a_cursor_of_another_order_is_refused_by_name(filled: Store) -> None:
    cursor = filled.summaries(sort="number", limit=1).cursor
    assert cursor is not None

    with pytest.raises(ValueError, match=f"The cursor {cursor} is not one"):
        filled.summaries(sort="title", cursor=cursor)
    with pytest.raises(ValueError, match=r"The cursor .* is not one"):
        filled.summaries(sort="number", descending=False, cursor=cursor)


@pytest.mark.parametrize("cursor", ["nonsense!", "e30", "WyJ1cGRhdGVkIix0cnVlLFtdXQ"])
def test_a_cursor_that_is_none_of_the_store_s_is_refused_by_name(
    filled: Store, cursor: str
) -> None:
    with pytest.raises(ValueError, match=f"Not a summary cursor: {cursor}"):
        filled.summaries(cursor=cursor)


def test_a_page_of_no_rows_is_refused(filled: Store) -> None:
    with pytest.raises(ValueError, match="at least one summary, not 0"):
        filled.summaries(limit=0)


def test_counts_are_per_repository_for_each_named_filter(filled: Store) -> None:
    counts = filled.count_summaries(
        {
            "failed": SummaryFilter(statuses=frozenset({"failed"})),
            "open": SummaryFilter(finished=False),
            "pull_requests": SummaryFilter(pull_request=True),
        }
    )

    assert [(row.slug, row.issues, row.updated_at, row.counts) for row in counts] == [
        (
            "acme/gadgets",
            2,
            f"{DAY}T10:05:00+00:00",
            {"failed": 0, "open": 1, "pull_requests": 1},
        ),
        (
            "acme/widgets",
            4,
            f"{DAY}T10:03:00+00:00",
            {"failed": 1, "open": 4, "pull_requests": 1},
        ),
    ]


def test_counts_cover_only_what_the_outer_filter_matches(filled: Store) -> None:
    counts = filled.count_summaries(
        {"waiting": SummaryFilter(waiting=True)},
        SummaryFilter(repository="acme/widgets", finished=False),
    )

    assert [(row.slug, row.issues, row.counts) for row in counts] == [
        ("acme/widgets", 4, {"waiting": 1})
    ]


def test_a_count_naming_a_repository_is_refused(filled: Store) -> None:
    with pytest.raises(ValueError, match="names repository acme/widgets"):
        filled.count_summaries({"x": SummaryFilter(repository="acme/widgets")})


def test_a_saved_log_moves_its_issue_between_filters(
    filled: Store, clock: Clock
) -> None:
    _save(filled, clock, "acme/widgets", 3, "11:00", "pr_open", waiting=None)

    assert _numbers(filled, SummaryFilter(waiting=True)) == []
    assert _numbers(filled, SummaryFilter(statuses=frozenset({"pr_open"}))) == [3, 4]


def test_summaries_name_no_issue_of_another_host(filled: Store) -> None:
    path = filled.path  # type: ignore[attr-defined]
    other = SQLiteStore(path, GitHubHost("https://github.example.com"))

    assert other.summaries().summaries == []
    assert other.count_summaries({}) == []


def test_each_count_agrees_with_the_page_of_the_same_filter(
    filled: Store, clock: Clock
) -> None:
    """Counts split by the issues each filter can match; a page reads them all."""
    _save(filled, clock, "acme/gadgets", 7, "09:00", "merged")
    _save(filled, clock, "acme/gadgets", 8, "11:00", "closed")
    # Merged, then saved open again, which clears when it finished.
    _save(filled, clock, "acme/widgets", 10, "11:01", "merged")
    _save(filled, clock, "acme/widgets", 10, "11:02", "pr_open")
    filled.learn_pull_request(
        IssueReference("acme", "widgets", 4),
        9,
        lambda kept: replace(kept, checks="failing", mergeable="conflict"),
    )
    filled.learn_pull_request(
        IssueReference("acme", "gadgets", 5),
        10,
        lambda kept: replace(kept, checks="passing", review="approved"),
    )
    named = {
        "open": SummaryFilter(finished=False),
        "running": SummaryFilter(not_statuses=frozenset({"new", "merged", "closed"})),
        "failed": SummaryFilter(statuses=frozenset({"failed"})),
        "finished": SummaryFilter(finished=True),
        "merged": SummaryFilter(statuses=frozenset({"merged"})),
        "merged_since": SummaryFilter(
            statuses=frozenset({"merged"}), finished_since=_at("10:00")
        ),
        "ended_since": SummaryFilter(finished_since=_at("10:30")),
        "waiting": SummaryFilter(waiting=True),
        "stale": SummaryFilter(
            not_statuses=frozenset({"merged", "closed"}), updated_before=_at("10:03")
        ),
        "failing": SummaryFilter(finished=False, checks=frozenset({"failing"})),
        "approved": SummaryFilter(review=frozenset({"approved"})),
        "titled": SummaryFilter(title="issue 1"),
    }

    for where in (
        SummaryFilter(),
        SummaryFilter(repository="acme/widgets"),
        SummaryFilter(pull_request=True),
    ):
        counts = filled.count_summaries(named, where)
        for row in counts:
            scope = replace(where, repository=row.slug)
            assert row.issues == len(_numbers(filled, scope))
            assert row.counts == {
                name: len(
                    _numbers(
                        filled,
                        replace(
                            each,
                            repository=row.slug,
                            pull_request=where.pull_request,
                        ),
                    )
                )
                for name, each in named.items()
            }, (where, row.slug)
        assert {row.slug for row in counts} == (
            {"acme/widgets"} if where.repository else {"acme/gadgets", "acme/widgets"}
        )
    assert filled.count_summaries(named)[1].counts == {
        "open": 5,
        "running": 4,
        "failed": 1,
        "finished": 0,
        "merged": 0,
        "merged_since": 0,
        "ended_since": 0,
        "waiting": 1,
        "stale": 3,
        "failing": 1,
        "approved": 0,
        "titled": 2,
    }


def test_counts_and_pages_read_indexes_not_the_logs(filled: Store) -> None:
    """Each row's log spills over pages, so every scan must stay in an index."""
    assert isinstance(filled, SQLiteStore)
    statements: list[str] = []
    connection = filled._connection()
    connection.set_trace_callback(statements.append)
    try:
        filled.count_summaries(
            {
                "failed": SummaryFilter(statuses=frozenset({"failed"})),
                "merged": SummaryFilter(
                    statuses=frozenset({"merged"}), finished_since=_at("10:00")
                ),
            }
        )
        filled.summaries(SummaryFilter(finished=False, title="issue"), limit=2)
    finally:
        connection.set_trace_callback(None)

    plans = [
        " / ".join(
            str(row[3]) for row in connection.execute(f"EXPLAIN QUERY PLAN {statement}")
        )
        for statement in statements
        if statement.startswith("SELECT") and "FROM issues" in statement
    ]
    assert len(plans) == 4, plans
    for plan, index in zip(
        plans,
        (
            "issues_by_repository",
            "issues_unfinished",
            "issues_by_finished",
            "issues_unfinished",
        ),
        strict=True,
    ):
        assert f"USING INDEX {index}" in plan or (
            f"USING COVERING INDEX {index}" in plan
        ), plan


def _page_plan(store: Store, where: SummaryFilter, sort: SummarySort) -> str:
    """The query plan of the first page `where` and `sort` read."""
    assert isinstance(store, SQLiteStore)
    statements: list[str] = []
    connection = store._connection()
    connection.set_trace_callback(statements.append)
    try:
        store.summaries(where, sort, limit=2)
    finally:
        connection.set_trace_callback(None)
    (statement,) = [each for each in statements if "FROM issues" in each]
    return " / ".join(
        str(row[3]) for row in connection.execute(f"EXPLAIN QUERY PLAN {statement}")
    )


@pytest.mark.parametrize("sort", ["number", "updated", "repository"])
def test_a_page_of_only_unfinished_issues_scans_their_index(
    filled: Store, sort: SummarySort
) -> None:
    """The few unfinished issues, not every issue the store ever held."""
    plan = _page_plan(filled, SummaryFilter(waiting=True, finished=False), sort)

    assert "USING INDEX issues_unfinished" in plan, plan


@pytest.mark.parametrize(
    "where",
    [SummaryFilter(), SummaryFilter(finished=True), SummaryFilter(waiting=True)],
)
def test_a_page_that_can_hold_finished_issues_scans_the_summaries_index(
    filled: Store, where: SummaryFilter
) -> None:
    plan = _page_plan(filled, where, "number")

    assert "issues_summarized" in plan, plan


@pytest.mark.parametrize(
    ("sort", "descending", "numbers"),
    [
        ("updated", True, [6, 4, 3, 2, 1]),
        ("created", False, [1, 2, 3, 4, 6]),
        ("number", False, [1, 2, 3, 4, 6]),
        ("number", True, [6, 4, 3, 2, 1]),
        ("title", False, [1, 2, 3, 4, 6]),
        ("status", False, [2, 3, 6, 1, 4]),
        ("repository", False, [6, 1, 2, 3, 4]),
    ],
)
def test_unfinished_issues_page_by_cursor_in_every_order(
    filled: Store, sort: SummarySort, descending: bool, numbers: list[int]
) -> None:
    unfinished = SummaryFilter(finished=False)
    seen: list[int] = []
    cursor = None
    for _ in range(4):
        page = filled.summaries(unfinished, sort, descending, cursor, limit=2)
        seen.extend(summary.number for summary in page.summaries)
        if (cursor := page.cursor) is None:
            break

    assert seen == numbers

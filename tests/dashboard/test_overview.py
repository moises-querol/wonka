"""The overview, the paged lists, and which logs they read."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from wonka.dashboard import api
from wonka.dashboard.groups import Counts
from wonka.dashboard.lists import ListParams, issue_list
from wonka.dashboard.overview import overview
from wonka.git import GITHUB_COM, IssueReference
from wonka.store import Store, open_store
from wonka.store import sqlite as sqlite_store
from wonka.workspace.log import LOG_VERSION

# A Wednesday; its week began on Monday the 7th.
NOW = datetime.fromisoformat("2026-12-09T12:00:00+00:00")


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return open_store(tmp_path / "workspace")


def save(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
    number: int,
    status: str,
    saved: str,
    slug: str = "acme/widgets",
    **fields: Any,
) -> None:
    """Save a log of `status` as if at `saved`, an ISO time in UTC."""
    monkeypatch.setattr(sqlite_store, "_now", lambda: saved)
    store.save_log(
        IssueReference.from_slug(slug, number, GITHUB_COM),
        {
            "version": LOG_VERSION,
            "issue": {"title": f"Issue {number}"},
            "status": status,
            "runs": [],
            **fields,
        },
    )


@pytest.fixture
def filled(store: Store, monkeypatch: pytest.MonkeyPatch) -> Store:
    """Issues of two repositories, saved over the days before `NOW`."""
    pull_request = {"number": 3, "url": "https://github.com/acme/widgets/pull/3"}
    for number, status, saved, slug, fields in [
        (1, "implementing", "2026-12-09T10:30:00+00:00", "acme/widgets", {}),
        (2, "implementing", "2026-12-09T09:59:59+00:00", "acme/widgets", {}),
        (3, "reviewing", "2026-12-09T09:00:00+00:00", "acme/gadgets", {}),
        (4, "failed", "2026-12-08T10:00:00+00:00", "acme/widgets", {}),
        (5, "failed", "2026-12-01T10:00:00+00:00", "acme/gadgets", {}),
        (6, "pr_open", "2026-12-09T08:00:00+00:00", "acme/widgets", {}),
        (7, "merged", "2026-12-09T00:00:00+00:00", "acme/widgets", {}),
        (8, "merged", "2026-12-07T00:00:00+00:00", "acme/gadgets", {}),
        (9, "merged", "2026-12-06T23:59:59+00:00", "acme/gadgets", {}),
        (10, "closed", "2026-12-08T00:00:00+00:00", "acme/gadgets", {}),
        (
            11,
            "implementing",
            "2026-12-09T11:30:00+00:00",
            "acme/widgets",
            {
                "pull_request": pull_request,
                "waiting": {"situation": "attention", "since": "x"},
            },
        ),
        (
            12,
            "merged",
            "2026-12-09T10:00:00+00:00",
            "acme/widgets",
            {"waiting": {"situation": "attention"}},
        ),
    ]:
        save(store, monkeypatch, number, status, saved, slug, **fields)
    return store


def test_overview_counts_every_group_across_and_per_repository(
    filled: Store,
) -> None:
    answer = overview(filled, now=NOW)

    widgets = Counts(
        issues=7,
        open=5,
        running=3,
        failed=1,
        waiting=1,
        pull_requests=1,
        merged_today=2,
        merged_week=2,
        stale=1,
    )
    gadgets = Counts(
        issues=5,
        open=2,
        running=1,
        failed=1,
        merged_week=1,
        stale=1,
    )
    assert answer.error is None
    assert [
        (row.slug, row.state, row.counts, row.updated_at) for row in answer.repositories
    ] == [
        ("acme/gadgets", "running", gadgets, "2026-12-09T09:00:00+00:00"),
        ("acme/widgets", "running", widgets, "2026-12-09T11:30:00+00:00"),
    ]
    assert answer.counts == widgets.add(gadgets)
    assert answer.as_of == "2026-12-09T12:00:00+00:00"


def test_stale_is_an_active_issue_unsaved_for_two_hours_or_the_rule_given(
    filled: Store,
) -> None:
    default = overview(filled, now=NOW)
    hourly = overview(filled, stale_after=timedelta(hours=1), now=NOW)

    assert default.stale_after == 7200
    assert [row.number for row in default.oldest_stale] == [3, 2]
    assert hourly.stale_after == 3600
    assert [row.number for row in hourly.oldest_stale] == [3, 2, 1]
    assert hourly.counts.stale == 3


def test_overview_names_the_oldest_failed_issues_first_with_links(
    filled: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(20, 26):
        save(filled, monkeypatch, number, "failed", f"2026-11-{number}T00:00:00+00:00")

    oldest = overview(filled, now=NOW).oldest_failed

    assert [row.number for row in oldest] == [20, 21, 22, 23, 24]
    assert oldest[0].url == "https://github.com/acme/widgets/issues/20"
    assert (oldest[0].title, oldest[0].status) == ("Issue 20", "failed")


def test_a_missing_store_is_an_empty_overview_and_stays_absent(tmp_path: Path) -> None:
    store = open_store(tmp_path / "workspace")

    answer = overview(store, now=NOW)

    assert (answer.counts, answer.repositories, answer.oldest_failed) == (
        Counts(),
        [],
        [],
    )
    assert not store.exists()


@pytest.mark.parametrize(
    ("status", "numbers"),
    [
        ("open", [1, 2, 3, 4, 5, 6, 11]),
        ("all", list(range(1, 13))),
        ("running", [1, 2, 3, 11]),
        ("failed", [4, 5]),
        ("waiting", [11]),
        ("pull_requests", [11]),
        ("merged_today", [7, 12]),
        ("merged_week", [7, 8, 12]),
        ("stale", [2, 3]),
        ("closed", [10]),
        ("no_such_status", []),
    ],
)
def test_each_count_links_to_a_list_of_the_issues_it_counts(
    filled: Store, status: str, numbers: list[int]
) -> None:
    listed = issue_list(
        filled, ListParams(status=status, sort="number", limit=200), now=NOW
    )

    assert sorted(card.number for card in listed.issues) == numbers
    counted = listed.counts.model_dump().get(status)
    if counted is not None:
        assert counted == len(numbers)


def test_a_list_pages_with_its_cursor_and_filters_by_title_and_repository(
    filled: Store,
) -> None:
    query = ListParams(status="all", repository="acme/gadgets", sort="number", limit=2)

    first = issue_list(filled, query, now=NOW)
    second = issue_list(filled, query.model_copy(update={"cursor": first.cursor}))
    titled = issue_list(filled, ListParams(status="all", q="issue 1"), now=NOW)

    assert [card.number for card in first.issues] == [3, 5]
    assert [card.number for card in second.issues] == [8, 9]
    assert (first.repository, first.counts.issues) == ("acme/gadgets", 5)
    assert {card.slug for card in first.issues} == {"acme/gadgets"}
    assert sorted(card.number for card in titled.issues) == [1, 10, 11, 12]


def test_a_poll_since_its_last_answer_gets_only_what_was_saved_since(
    filled: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = issue_list(filled, ListParams(status="all"), now=NOW)
    since = datetime.fromisoformat(before.as_of)

    unchanged = issue_list(filled, ListParams(status="all", since=since), now=NOW)
    save(filled, monkeypatch, 4, "implementing", "2026-12-09T12:00:30+00:00")
    changed = issue_list(filled, ListParams(status="all", since=since), now=NOW)

    assert unchanged.issues == []
    assert [card.number for card in changed.issues] == [4]
    assert changed.counts.issues == 12


def test_a_since_without_a_zone_is_utc(filled: Store) -> None:
    listed = issue_list(
        filled,
        ListParams(status="all", since=datetime(2026, 12, 9, 11, 0)),
        now=NOW,
    )

    assert sorted(card.number for card in listed.issues) == [11]


def test_the_sidebar_and_overview_read_no_log_and_a_list_only_its_rows(
    filled: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[int] = []
    log = filled.log

    def spy(issue: IssueReference) -> dict[str, object] | None:
        read.append(issue.number)
        return log(issue)

    monkeypatch.setattr(filled, "log", spy)

    api.sidebar(filled, now=NOW)
    overview(filled, now=NOW)
    assert read == []

    issue_list(filled, ListParams(status="failed", limit=1), now=NOW)
    assert read == [4]

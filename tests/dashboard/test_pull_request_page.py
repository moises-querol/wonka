"""Each pull request's checks, review, and mergeability in the dashboard."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from wonka.dashboard.app import create_app
from wonka.dashboard.issue import issue_page
from wonka.dashboard.lists import ListParams, issue_list
from wonka.dashboard.overview import overview
from wonka.git import GITHUB_COM, IssueReference
from wonka.store import PullRequestCondition, Store, open_store
from wonka.store import sqlite as sqlite_store
from wonka.workspace.log import LOG_VERSION

NOW = datetime.fromisoformat("2026-12-09T12:00:00+00:00")
LEARNED = "2026-12-09T11:00:00+00:00"
# Each issue's pull request, as last learned; issue 6 has none learned, and
# issue 7 merged with its checks failing.
CONDITIONS: dict[int, dict[str, Any]] = {
    1: {"checks": "failing"},
    2: {"checks": "passing", "review": "changes_requested"},
    3: {"checks": "pending", "mergeable": "conflict"},
    4: {"checks": "passing", "review": "approved", "mergeable": "clean"},
    5: {"checks": "passing", "review": "approved", "mergeable": "unknown"},
    7: {"checks": "failing"},
}


def _issue(number: int) -> IssueReference:
    return IssueReference.from_slug("acme/widgets", number, GITHUB_COM)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Store:
    store = open_store(tmp_path / "workspace")
    monkeypatch.setattr(sqlite_store, "_now", lambda: "2026-12-09T10:00:00+00:00")
    for number in range(1, 8):
        store.save_log(
            _issue(number),
            {
                "version": LOG_VERSION,
                "repository": "acme/widgets",
                "issue": {"title": f"Issue {number}"},
                "status": "merged" if number == 7 else "pr_open",
                "pull_request": {"number": 100 + number, "url": "u"},
                "runs": [],
            },
        )
    monkeypatch.setattr(sqlite_store, "_now", lambda: LEARNED)
    for number, values in CONDITIONS.items():
        store.learn_pull_request(
            _issue(number),
            None,
            lambda condition, v=values: condition.learned(LEARNED, **v),
        )
    return store


def test_the_overview_counts_what_needs_a_person_and_what_is_ready(
    store: Store,
) -> None:
    counts = overview(store, now=NOW).counts

    assert (
        counts.checks_failing,
        counts.changes_requested,
        counts.conflicts,
        counts.ready,
    ) == (1, 1, 1, 1)


@pytest.mark.parametrize(
    ("status", "numbers"),
    [
        ("checks_failing", [1]),
        ("changes_requested", [2]),
        ("conflicts", [3]),
        ("ready", [4]),
    ],
)
def test_each_count_lists_its_issues(
    store: Store, status: str, numbers: list[int]
) -> None:
    listed = issue_list(store, ListParams(status=status), now=NOW)

    assert sorted(card.number for card in listed.issues) == numbers
    assert listed.counts.model_dump()[status] == len(numbers)


@pytest.mark.parametrize(
    ("params", "numbers"),
    [
        ({"checks": "passing"}, [2, 4, 5]),
        ({"checks": "failing", "status": "all"}, [1, 7]),
        ({"review": "approved"}, [4, 5]),
        ({"mergeable": "unknown"}, [5]),
        ({"checks": "passing", "review": "approved"}, [4, 5]),
    ],
)
def test_lists_filter_by_each_part(
    store: Store, params: dict[str, str], numbers: list[int]
) -> None:
    listed = issue_list(store, ListParams.model_validate(params), now=NOW)

    assert sorted(card.number for card in listed.issues) == numbers


def test_a_row_shows_the_state_and_when_it_was_learned(store: Store) -> None:
    cards = {
        card.number: card.pull_request_condition
        for card in issue_list(store, ListParams(), now=NOW).issues
    }

    assert cards[6] is None
    assert cards[3] == PullRequestCondition(
        checks="pending",
        checks_at=LEARNED,
        mergeable="conflict",
        mergeable_at=LEARNED,
    )


def test_the_issue_page_shows_the_state(store: Store) -> None:
    page = issue_page(store, "acme/widgets", 2)

    assert page is not None
    assert page.card.pull_request_condition == PullRequestCondition(
        checks="passing",
        checks_at=LEARNED,
        review="changes_requested",
        review_at=LEARNED,
    )


def test_a_poll_gets_an_issue_whose_pull_request_was_learned_of_since(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    since = datetime.fromisoformat("2026-12-09T11:30:00+00:00")
    monkeypatch.setattr(sqlite_store, "_now", lambda: "2026-12-09T11:45:00+00:00")
    store.learn_pull_request(
        _issue(6), None, lambda condition: condition.learned(LEARNED, review="none")
    )

    listed = issue_list(store, ListParams(status="all", since=since), now=NOW)

    assert [card.number for card in listed.issues] == [6]


def test_the_list_route_takes_each_part_and_refuses_an_unknown_value(
    store: Store,
) -> None:
    client = TestClient(create_app(lambda: store), base_url="http://127.0.0.1:8642")

    found = client.get("/api/issues", params={"mergeable": "conflict"})
    refused = client.get("/api/issues", params={"checks": "green"})

    assert [issue["number"] for issue in found.json()["issues"]] == [3]
    assert found.json()["issues"][0]["pull_request_condition"]["mergeable"] == (
        "conflict"
    )
    assert refused.status_code == 422

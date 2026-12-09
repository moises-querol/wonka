"""The pull requests list route: views, filters, paging, counts, and polls."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from wonka.dashboard.app import create_app
from wonka.git import GITHUB_COM, IssueReference
from wonka.store import Store, open_store
from wonka.store import sqlite as sqlite_store
from wonka.workspace.log import LOG_VERSION

BASE_URL = "http://127.0.0.1:8642"
# The route counts today from midnight UTC of the real clock.
TODAY = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
YESTERDAY = TODAY - timedelta(days=1)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def save(
    store: Store,
    monkeypatch: pytest.MonkeyPatch,
    slug: str,
    number: int,
    status: str,
    saved: datetime,
    pull_request: int | None = None,
    opened: datetime | None = None,
    **fields: Any,
) -> None:
    """Save a log as if at `saved`; `opened` is when its publishing run ended."""
    monkeypatch.setattr(sqlite_store, "_now", lambda: _iso(saved))
    log: dict[str, Any] = {
        "version": LOG_VERSION,
        "issue": {"title": f"Issue {number}"},
        "status": status,
        "runs": [],
        **fields,
    }
    if pull_request is not None:
        log["pull_request"] = {"number": pull_request, "url": "u"}
    if opened is not None:
        log["runs"] = [
            {
                "run": 1,
                "trigger": "new",
                "started_at": _iso(opened - timedelta(hours=1)),
                "finished_at": _iso(opened),
                "outcome": "published",
                "rounds": [],
            }
        ]
    store.save_log(IssueReference.from_slug(slug, number, GITHUB_COM), log)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Store:
    """Pull requests of two repositories: open, merged, closed, and none.

    Today's saves are seconds after midnight, so none is after the clock.
    """
    store = open_store(tmp_path / "workspace")
    second = timedelta(seconds=1)
    widgets, gadgets = "acme/widgets", "acme/gadgets"
    save(store, monkeypatch, widgets, 1, "pr_open", TODAY + second, 11, TODAY)
    save(store, monkeypatch, widgets, 2, "pr_open", YESTERDAY, 12, YESTERDAY)
    save(
        store,
        monkeypatch,
        gadgets,
        3,
        "reviewing",
        TODAY + 2 * second,
        13,
        YESTERDAY,
        issue={"title": "Fix the gadget"},
    )
    save(store, monkeypatch, widgets, 4, "merged", TODAY + 3 * second, 14, YESTERDAY)
    save(store, monkeypatch, gadgets, 5, "closed", YESTERDAY + second, 15, YESTERDAY)
    save(store, monkeypatch, widgets, 6, "implementing", TODAY)
    return store


@pytest.fixture
def client(store: Store) -> TestClient:
    return TestClient(create_app(lambda: store), base_url=BASE_URL)


def _numbers(answer: dict[str, Any], key: str = "pull_requests") -> list[int]:
    return [row["number"] for row in answer[key]]


def test_the_list_holds_open_pull_requests_newest_first(client: TestClient) -> None:
    answer = client.get("/api/pull-requests").json()

    assert answer["view"] == "open"
    assert _numbers(answer) == [13, 11, 12]
    first = answer["pull_requests"][0]
    assert first == {
        "slug": "acme/gadgets",
        "number": 13,
        "url": "https://github.com/acme/gadgets/pull/13",
        "issue": 3,
        "issue_url": "https://github.com/acme/gadgets/issues/3",
        "title": "Fix the gadget",
        "status": "reviewing",
        "state": "open",
        "opened_at": _iso(YESTERDAY),
        "updated_at": _iso(TODAY + timedelta(seconds=2)),
        "finished_at": None,
        "condition": None,
    }
    assert answer["left"] == []
    assert answer["counts"] == {
        "open": 3,
        "opened_today": 1,
        "merged_today": 1,
        "all": 5,
    }


def test_all_adds_merged_and_closed_pull_requests(client: TestClient) -> None:
    answer = client.get("/api/pull-requests?view=all&sort=number").json()

    assert _numbers(answer) == [11, 12, 13, 14, 15]
    assert [row["state"] for row in answer["pull_requests"]] == [
        "open",
        "open",
        "open",
        "merged",
        "closed",
    ]


@pytest.mark.parametrize(
    ("view", "numbers"), [("opened_today", [11]), ("merged_today", [14])]
)
def test_a_stat_card_s_view_lists_what_it_counts(
    client: TestClient, view: str, numbers: list[int]
) -> None:
    assert _numbers(client.get(f"/api/pull-requests?view={view}").json()) == numbers


def test_repository_and_search_narrow_the_rows_and_counts(client: TestClient) -> None:
    gadgets = client.get("/api/pull-requests?repository=acme/gadgets&view=all").json()
    searched = client.get("/api/pull-requests?q=gadget").json()

    assert _numbers(gadgets) == [13, 15]
    assert gadgets["counts"] == {
        "open": 1,
        "opened_today": 0,
        "merged_today": 0,
        "all": 2,
    }
    assert _numbers(searched) == [13]
    assert searched["counts"]["all"] == 1


def test_a_cursor_pages_through_every_pull_request_once(client: TestClient) -> None:
    first = client.get("/api/pull-requests?sort=number&limit=2").json()
    second = client.get(
        f"/api/pull-requests?sort=number&limit=2&cursor={first['cursor']}"
    ).json()

    assert _numbers(first) == [11, 12]
    assert _numbers(second) == [13]
    assert second["cursor"] is None


def test_a_bad_sort_or_cursor_answers_400_by_name(client: TestClient) -> None:
    sort = client.get("/api/pull-requests?sort=size")
    cursor = client.get("/api/pull-requests?cursor=nonsense")

    assert sort.status_code == 400
    assert "No order size." in sort.json()["detail"]
    assert cursor.status_code == 400
    assert "nonsense" in cursor.json()["detail"]
    assert client.get("/api/pull-requests?view=draft").status_code == 422


def test_a_poll_gets_a_new_pull_request_and_the_ones_that_left(
    client: TestClient, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = client.get("/api/pull-requests").json()
    later = datetime.fromisoformat(before["as_of"]) + timedelta(minutes=1)
    save(store, monkeypatch, "acme/widgets", 7, "pr_open", later, 17, later)
    save(store, monkeypatch, "acme/widgets", 1, "merged", later, 11, TODAY)
    save(store, monkeypatch, "acme/widgets", 8, "implementing", later)

    poll = client.get("/api/pull-requests", params={"since": before["as_of"]}).json()
    naive = client.get(f"/api/pull-requests?since={later:%Y-%m-%dT%H:%M:%S}").json()

    assert _numbers(poll) == [17]
    assert _numbers(poll, "left") == [11]
    assert poll["left"][0]["state"] == "merged"
    assert poll["counts"]["open"] == 3
    assert (_numbers(naive), _numbers(naive, "left")) == ([17], [11])


def test_a_poll_of_all_pull_requests_drops_none(
    client: TestClient, store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = client.get("/api/pull-requests?view=all").json()
    later = datetime.fromisoformat(before["as_of"]) + timedelta(minutes=1)
    save(store, monkeypatch, "acme/widgets", 1, "closed", later, 11, TODAY)

    poll = client.get(
        "/api/pull-requests", params={"view": "all", "since": before["as_of"]}
    ).json()

    assert _numbers(poll) == [11]
    assert poll["pull_requests"][0]["state"] == "closed"
    assert poll["left"] == []


def test_no_database_answers_an_empty_list(tmp_path: Path) -> None:
    store = open_store(tmp_path / "empty")
    client = TestClient(create_app(lambda: store), base_url=BASE_URL)

    answer = client.get("/api/pull-requests").json()

    assert (answer["pull_requests"], answer["counts"]["all"]) == ([], 0)
    assert not store.exists()


def test_the_sidebar_counts_the_navigation(client: TestClient) -> None:
    counts = client.get("/api/sidebar").json()["counts"]

    assert (counts["pull_requests"], counts["open"], counts["waiting"]) == (3, 4, 0)

"""The overview and a page of 50 rows answer fast with 5,000 issues.

Marked slow, so `make test` leaves it out; `make test-slow` runs it.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wonka.dashboard.app import create_app
from wonka.git import GITHUB_COM, IssueReference
from wonka.store import Store, open_store
from wonka.workspace.log import LOG_VERSION

ISSUES = 5000
BUDGET_SECONDS = 0.2
STATUSES = ("new", "planned", "implementing", "pr_open", "failed", "merged", "closed")
# A planning entry of about 20 KB, so each log spills over several pages.
PLANNING = [
    {
        "model": "m",
        "usage": {},
        "tool_calls": [
            {
                "tool": "read_file",
                "args": {"path": "src/" + "x" * 40},
                "result": "y" * 400,
            }
            for _ in range(40)
        ],
    }
]


def _fill(store: Store) -> None:
    for number in range(1, ISSUES + 1):
        slug = f"acme/repository-{number % 50}"
        log: dict[str, object] = {
            "version": LOG_VERSION,
            "issue": {"title": f"Issue {number}", "url": f"u{number}"},
            "status": STATUSES[number % len(STATUSES)],
            "planning": PLANNING,
            "runs": [
                {"run": 1, "trigger": "plan", "outcome": "published", "rounds": []}
            ],
        }
        if number % 3 == 0:
            log["pull_request"] = {"number": number, "url": f"p{number}"}
        if number % 11 == 0:
            log["waiting"] = {"situation": "attention", "since": "2026-12-01T00:00:00"}
        store.save_log(IssueReference.from_slug(slug, number, GITHUB_COM), log)


def _fastest(call: Callable[[], object]) -> float:
    """The fastest of five calls, in seconds, after one that warms up."""
    call()
    times = []
    for _ in range(5):
        started = time.perf_counter()
        call()
        times.append(time.perf_counter() - started)
    return min(times)


@pytest.mark.slow
def test_the_overview_and_a_page_of_50_answer_in_200_ms(tmp_path: Path) -> None:
    store = open_store(tmp_path / "workspace")
    _fill(store)
    client = TestClient(create_app(lambda: store), base_url="http://127.0.0.1:8642")

    def get(route: str) -> Callable[[], object]:
        def call() -> object:
            response = client.get(route)
            assert response.status_code == 200, route
            return response.json()

        return call

    routes = (
        "/api/overview",
        "/api/sidebar",
        "/api/issues?limit=50",
        "/api/issues?status=failed&sort=-number&limit=50",
        "/api/issues?status=all&q=issue%2049&sort=title&limit=50",
        "/api/repositories/acme/repository-7?limit=50",
    )
    answered = {route: _fastest(get(route)) for route in routes}

    assert len(get("/api/issues?limit=50")()["issues"]) == 50  # type: ignore[index]
    slow = {
        route: seconds
        for route, seconds in answered.items()
        if seconds >= BUDGET_SECONDS
    }
    assert not slow, answered

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wonka.dashboard.app import create_app
from wonka.dashboard.health import Sources
from wonka.dashboard.usage import budget, usage
from wonka.git import GITHUB_COM, IssueReference
from wonka.store import Store, open_store
from wonka.workspace.log import LOG_VERSION

BASE_URL = "http://127.0.0.1:8642"
NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)


def _usage(uncached: int, read: int = 0, written: int = 0, output: int = 0) -> dict:
    return {
        "input_tokens": uncached + read + written,
        "output_tokens": output,
        "input_token_details": {"cache_read": read, "cache_creation": written},
    }


def _run(number: int, started_at: str, **body: object) -> dict:
    return {
        "run": number,
        "trigger": "label",
        "started_at": started_at,
        "finished_at": started_at,
        "outcome": "published",
        "rounds": [],
        "model_calls": [],
        **body,
    }


def _save(store: Store, slug: str, number: int, runs: list[dict]) -> None:
    store.save_log(
        IssueReference.from_slug(slug, number, GITHUB_COM),
        {
            "version": LOG_VERSION,
            "repository": slug,
            "issue": {"url": "u", "number": number, "title": "T"},
            "status": "pr_open",
            "runs": runs,
        },
    )


@pytest.fixture
def store(tmp_path: Path) -> Store:
    store = open_store(tmp_path / "workspace")
    _save(
        store,
        "acme/widgets",
        1,
        [
            _run(
                1,
                "2026-12-08T09:00:00+00:00",
                rounds=[
                    {
                        "round": 1,
                        "model": "opus",
                        "usage": _usage(100, read=50, written=10, output=40),
                        "review": {"model": "sonnet", "usage": _usage(30, output=5)},
                    }
                ],
                model_calls=[{"purpose": "commit", "model": "haiku", "usage": {}}],
            ),
            _run(
                2,
                "2026-12-06T23:59:00+00:00",
                rounds=[{"round": 1, "model": "opus", "usage": _usage(200)}],
            ),
            # Outside a 7-day range, inside a 30-day one.
            _run(
                3,
                "2026-11-20T10:00:00+00:00",
                rounds=[{"round": 1, "model": "opus", "usage": _usage(1000)}],
            ),
        ],
    )
    _save(
        store,
        "acme/gadgets",
        4,
        [
            _run(
                1,
                "2026-12-08T01:00:00+00:00",
                refactor={"model": "sonnet", "usage": _usage(0, output=15)},
            )
        ],
    )
    return store


def test_usage_sums_each_model_per_day_with_its_statistics(store: Store) -> None:
    found = usage(store, 7, "model", "all", now=NOW)

    assert found.days == [f"2026-12-0{day}" for day in range(2, 9)]
    assert found.totals == [0, 0, 0, 0, 200, 0, 200 + 35 + 15]
    assert found.total == 450
    [opus, sonnet] = found.series
    assert opus.model_dump() == {
        "name": "opus",
        "tokens": [0, 0, 0, 0, 200, 0, 200],
        "total": 400,
        "min": 0,
        "max": 200,
        "average": 57.1,
        "share": 0.8889,
    }
    assert (sonnet.name, sonnet.tokens[-1], sonnet.share) == ("sonnet", 50, 0.1111)
    assert found.error is None


def test_usage_counts_each_kind_and_shows_one(store: Store) -> None:
    found = usage(store, 7, "model", "cache_read", now=NOW)

    assert found.kinds == {
        "input": 100 + 30 + 200,
        "cache_read": 50,
        "cache_creation": 10,
        "output": 40 + 5 + 15,
    }
    assert [(one.name, one.total) for one in found.series] == [("opus", 50)]
    assert found.total == 50
    output = usage(store, 7, "model", "output", now=NOW)
    assert [(one.name, one.total) for one in output.series] == [
        ("opus", 40),
        ("sonnet", 20),
    ]


def test_usage_by_repository_and_over_a_longer_range(store: Store) -> None:
    week = usage(store, 7, "repository", now=NOW)
    month = usage(store, 30, "repository", now=NOW)

    assert [(one.name, one.total) for one in week.series] == [
        ("acme/widgets", 435),
        ("acme/gadgets", 15),
    ]
    assert len(month.days) == 30
    assert month.days[0] == "2026-11-09"
    assert month.series[0].total == 1435
    assert len(usage(store, 90, now=NOW).days) == 90


def test_usage_refuses_another_range(store: Store) -> None:
    with pytest.raises(ValueError, match="No usage range of 14 days"):
        usage(store, 14, now=NOW)


def test_usage_of_an_empty_store_is_zero(tmp_path: Path) -> None:
    found = usage(open_store(tmp_path / "none"), 7, now=NOW)

    assert found.series == []
    assert found.totals == [0] * 7
    assert not (tmp_path / "none" / "wonka.db").exists()


def test_budget_sets_each_repository_against_the_limit(store: Store) -> None:
    store.add_daily_tokens("acme/widgets", date(2026, 12, 8), 1500)
    store.add_daily_tokens("acme/gadgets", date(2026, 12, 8), 250)
    store.add_daily_tokens("acme/gadgets", date(2026, 12, 7), 9000)

    found = budget(store, 1000, now=NOW)

    assert found.day == "2026-12-08"
    assert [spend.model_dump() for spend in found.repositories] == [
        {"slug": "acme/widgets", "tokens": 1500, "share": 1.5, "over": True},
        {"slug": "acme/gadgets", "tokens": 250, "share": 0.25, "over": False},
    ]
    unlimited = budget(store, None, now=NOW)
    assert unlimited.limit is None
    assert {spend.share for spend in unlimited.repositories} == {None}
    assert not any(spend.over for spend in unlimited.repositories)


def test_usage_and_budget_routes(store: Store) -> None:
    store.add_daily_tokens("acme/widgets", datetime.now(UTC).date(), 10)
    client = TestClient(
        create_app(lambda: store, sources=Sources(budget=lambda: 100)),
        base_url=BASE_URL,
    )

    answer = client.get("/api/usage?days=90&by=repository&kind=output")
    assert answer.status_code == 200
    assert (answer.json()["by"], len(answer.json()["days"])) == ("repository", 90)
    assert client.get("/api/usage").json()["kind"] == "all"
    assert client.get("/api/usage?days=14").json() == {
        "detail": "No usage range of 14 days: use one of 7, 30, 90."
    }
    assert client.get("/api/usage?by=issue").status_code == 422
    assert client.get("/api/usage/budget").json()["repositories"] == [
        {"slug": "acme/widgets", "tokens": 10, "share": 0.1, "over": False}
    ]

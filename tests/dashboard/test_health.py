from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from wonka.dashboard import health
from wonka.dashboard.app import create_app
from wonka.dashboard.health import CheckCache, Sources
from wonka.doctor.checklist import Result, State
from wonka.git import GITHUB_COM, IssueReference
from wonka.serve.store import FOLDER
from wonka.store import Outage, Store, open_store
from wonka.workspace.log import LOG_VERSION

BASE_URL = "http://127.0.0.1:8642"
NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
WORKING = IssueReference("acme", "widgets", 1, GITHUB_COM)
ORPHANED = IssueReference("acme", "widgets", 2, GITHUB_COM)
PASSING = [Result(State.PASS, "git installation", "git version 2.47")]


def _save(store: Store, issue: IssueReference, status: str, **log: object) -> None:
    store.save_log(
        issue,
        {
            "version": LOG_VERSION,
            "repository": issue.slug,
            "issue": {"url": "u", "number": issue.number, "title": f"Issue {issue}"},
            "status": status,
            "runs": [],
            **log,
        },
    )


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return open_store(tmp_path / "workspace")


def _pending(workspace: Path, *ages: timedelta) -> None:
    folder = workspace / FOLDER / "pending"
    folder.mkdir(parents=True)
    for order, age in enumerate(ages, start=1):
        path = folder / f"{order:012d}-delivery-{order}.json"
        path.write_text("{}")
        moment = (NOW - age).timestamp()
        os.utime(path, (moment, moment))


def test_no_pending_delivery_is_ok(tmp_path: Path) -> None:
    assert health.deliveries(tmp_path, NOW) == health.Deliveries()
    assert health.deliveries(None, NOW).ok


def test_deliveries_count_and_age_the_oldest(tmp_path: Path) -> None:
    _pending(tmp_path, timedelta(minutes=3), timedelta(seconds=20))

    found = health.deliveries(tmp_path, NOW)

    assert (found.ok, found.pending, found.oldest_seconds) == (True, 2, 180)
    assert found.oldest_at == "2026-12-08T14:57:00+00:00"


def test_a_delivery_waiting_too_long_fails(tmp_path: Path) -> None:
    _pending(tmp_path, health.DELIVERY_LATE + timedelta(seconds=1))

    assert not health.deliveries(tmp_path, NOW).ok


def test_outages_fail_while_a_model_is_out(store: Store) -> None:
    assert health.outages(store) == health.Outages()
    store.record_outage(Outage("opus", "2026-12-08T14:00:00+00:00", "unavailable"))

    found = health.outages(store)

    assert not found.ok
    assert [outage.model for outage in found.outages] == ["opus"]


def test_held_names_each_working_issue_its_step_and_age(store: Store) -> None:
    step = {"step": "implementing", "started_at": "2026-12-08T14:30:00+00:00"}
    _save(store, WORKING, "implementing", last_step=step)
    _save(store, IssueReference("acme", "widgets", 3, GITHUB_COM), "pr_open")

    with store.hold(WORKING):
        found = health.held(store, GITHUB_COM, NOW)

    assert found.ok
    [row] = found.issues
    assert (row.slug, row.number, row.step, row.since, row.seconds, row.held) == (
        "acme/widgets",
        1,
        "implementing",
        "2026-12-08T14:30:00+00:00",
        1800,
        True,
    )
    assert row.url == "https://github.com/acme/widgets/issues/1"


def test_a_working_issue_no_process_holds_fails(store: Store) -> None:
    _save(store, ORPHANED, "implementing")

    found = health.held(store, GITHUB_COM, NOW)

    assert not found.ok
    [row] = found.issues
    assert (row.number, row.step, row.held) == (2, "implementing", False)


def test_an_issue_held_at_rest_is_listed_as_held(store: Store) -> None:
    _save(store, WORKING, "pr_open")

    with store.hold(WORKING):
        found = health.held(store, GITHUB_COM, NOW)

    assert found.ok
    assert [(row.number, row.held) for row in found.issues] == [(1, True)]


def test_checks_fail_when_one_fails() -> None:
    failing = [*PASSING, Result(State.FAIL, "workspace", "not writable")]

    assert health.checks(CheckCache(lambda: PASSING)).ok
    found = health.checks(CheckCache(lambda: failing))
    assert not found.ok
    assert [check.state for check in found.checks] == ["PASS", "FAIL"]


def test_checks_are_kept_for_a_minute() -> None:
    runs: list[int] = []
    moment = [0.0]

    def run() -> list[Result]:
        runs.append(1)
        return PASSING

    cache = CheckCache(run, clock=lambda: moment[0])
    cache.results()
    moment[0] = health.CHECKS_KEPT.total_seconds() - 1
    cache.results()
    assert len(runs) == 1
    moment[0] = health.CHECKS_KEPT.total_seconds()
    cache.results()
    assert len(runs) == 2


def _unreadable_config() -> list[Result]:
    raise ValueError("config file unreadable")


def test_health_route_answers_each_part_on_its_own(
    store: Store, tmp_path: Path
) -> None:
    _save(store, ORPHANED, "implementing")
    sources = Sources(workspace=lambda: tmp_path, checks=_unreadable_config)
    client = TestClient(create_app(lambda: store, sources=sources), base_url=BASE_URL)

    answer = client.get("/api/health").json()

    assert answer["ok"] is False
    assert answer["deliveries"]["ok"] is True
    assert answer["outages"]["ok"] is True
    assert answer["held"]["ok"] is False
    assert answer["checks"] == {
        "ok": False,
        "checks": [],
        "checked_at": None,
        "error": "config file unreadable",
    }
    for part in ("deliveries", "outages", "held", "checks"):
        assert client.get(f"/api/health/{part}").json() == answer[part], part


def test_health_of_an_empty_workspace_is_ok(tmp_path: Path) -> None:
    store = open_store(tmp_path / "none")
    sources = Sources(workspace=lambda: tmp_path, checks=lambda: PASSING)
    client = TestClient(create_app(lambda: store, sources=sources), base_url=BASE_URL)

    answer = client.get("/api/health").json()

    assert answer["ok"] is True
    assert answer["checks"]["checks"][0]["name"] == "git installation"
    assert not (tmp_path / "none" / "wonka.db").exists()

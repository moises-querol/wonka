from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from helpers import PULL_REQUEST_URL

from wonka.dashboard import api
from wonka.dashboard.groups import ALL
from wonka.dashboard.lists import ListParams, issue_list
from wonka.git import GITHUB_COM, IssueReference
from wonka.store import SchemaChangedError, Store, open_store
from wonka.store import sqlite as sqlite_store
from wonka.workspace.log import LOG_VERSION

ISSUE_URL = "https://github.com/acme/widgets/issues/{number}"


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return open_store(tmp_path / "workspace")


def save(
    store: Store,
    number: int,
    slug: str = "acme/widgets",
    **fields: Any,
) -> dict[str, Any]:
    """Save a valid log of issue `number`, with `fields` over its defaults."""
    log: dict[str, Any] = {
        "version": LOG_VERSION,
        "repository": slug,
        "issue": {
            "url": f"https://github.com/{slug}/issues/{number}",
            "number": number,
            "title": f"Issue {number}",
        },
        "branch": None,
        "status": "planned",
        "updated_at": "2026-12-01T10:00:00+00:00",
        "planning": [_planning()],
        "runs": [],
        **fields,
    }
    store.save_log(IssueReference.from_slug(slug, number, GITHUB_COM), log)
    return log


def _planning(**fields: Any) -> dict[str, Any]:
    """A planning entry; a field given as None is left out."""
    entry = {
        "model": "m",
        "tool_calls": [],
        "usage": {},
        "started_at": "2026-12-01T09:00:00+00:00",
        "finished_at": "2026-12-01T09:05:00+00:00",
        **fields,
    }
    return {key: value for key, value in entry.items() if value is not None}


def _round(
    number: int, exit_code: int | None = 0, passed: bool | None = True
) -> dict[str, Any]:
    tests = None if exit_code is None else {"exit_code": exit_code, "output_tail": ""}
    review = (
        None
        if passed is None
        else {
            "model": "m",
            "passed": passed,
            "criteria": [],
            "tool_calls": [],
            "usage": {},
        }
    )
    return {
        "round": number,
        "input": "plan",
        "tool_calls": [],
        "usage": {},
        "tests": tests,
        "review": review,
    }


def _run(
    number: int,
    rounds: list[dict[str, Any]],
    outcome: str | None = "published",
    refactor: str | bool | None = False,
) -> dict[str, Any]:
    run: dict[str, Any] = {
        "run": number,
        "trigger": "plan",
        "started_at": "2026-12-01T10:00:00+00:00",
        "finished_at": None if outcome is None else "2026-12-01T11:00:00+00:00",
        "outcome": outcome,
        "rounds": rounds,
        "model_calls": [],
    }
    if refactor is not False:
        run["refactor"] = {**_round(0), "round": "refactor", "outcome": refactor}
    return run


def listed(store: Store, status: str = "open", **params: Any) -> list[api.IssueCard]:
    """The cards of acme/widgets that a list of `status` shows, by number."""
    query = ListParams(
        status=status, repository="acme/widgets", sort="number", **params
    )
    return issue_list(store, query).issues


def card(store: Store, number: int) -> api.IssueCard:
    return next(card for card in listed(store, ALL) if card.number == number)


def test_sidebar_lists_each_repository_with_its_state_count_and_last_update(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    for day, (number, slug, status) in enumerate(
        [
            (1, "acme/gadgets", "implementing"),
            (3, "acme/tools", "failed"),
            (4, "acme/tools", "planned"),
            (5, "acme/widgets", "pr_open"),
            (6, "acme/widgets", "merged"),
            (2, "acme/gadgets", "planned"),
        ],
        start=1,
    ):
        saved = f"2026-12-0{day}T10:00:00+00:00"
        monkeypatch.setattr(sqlite_store, "_now", lambda saved=saved: saved)
        save(store, number, slug, status=status)

    sidebar = api.sidebar(store)

    assert sidebar.error is None
    assert [
        (entry.kind, entry.id, entry.state, entry.issues, entry.updated_at)
        for entry in sidebar.entries
    ] == [
        ("repository", "acme/gadgets", "running", 2, "2026-12-06T10:00:00+00:00"),
        ("repository", "acme/tools", "failed", 2, "2026-12-03T10:00:00+00:00"),
        ("repository", "acme/widgets", "passed", 1, "2026-12-05T10:00:00+00:00"),
    ]
    assert sidebar.entries[0].route == "/api/repositories/acme/gadgets"
    assert sidebar.entries[0].label == "acme/gadgets"


def test_sidebar_counts_finished_issues_only_with_all(store: Store) -> None:
    save(store, 1, status="merged")
    save(store, 2, status="closed")

    assert [entry.issues for entry in api.sidebar(store).entries] == [0]
    assert [entry.issues for entry in api.sidebar(store, show_all=True).entries] == [2]


def test_running_wins_over_failed_in_the_repository_state(store: Store) -> None:
    save(store, 1, status="failed")
    save(store, 2, status="testing")

    assert api.sidebar(store).entries[0].state == "running"


def test_card_shows_the_issue_its_step_and_links(store: Store) -> None:
    save(
        store,
        7,
        status="pr_open",
        pull_request={"number": 7, "url": PULL_REQUEST_URL},
        last_step={"step": "pr_open", "started_at": "x", "finished_at": "x"},
    )

    shown = card(store, 7)

    assert shown.model_dump(exclude={"trace"}) == {
        "slug": "acme/widgets",
        "number": 7,
        "url": ISSUE_URL.format(number=7),
        "title": "Issue 7",
        "status": "pr_open",
        "updated_at": "2026-12-01T10:00:00+00:00",
        "current_step": "pr_open",
        "step_error": None,
        "active": False,
        "pull_request_url": PULL_REQUEST_URL,
        "pull_request_condition": None,
        "error": None,
    }


def test_card_marks_an_issue_a_call_works_on_and_why_a_step_stopped(
    store: Store,
) -> None:
    save(store, 1, status="reviewing", last_step={"step": "reviewing"})
    save(
        store,
        2,
        status="failed",
        last_step={"step": "testing", "error": "tests failed", "finished_at": "x"},
    )

    assert (card(store, 1).active, card(store, 1).current_step) == (True, "reviewing")
    assert (card(store, 2).active, card(store, 2).step_error) == (
        False,
        "tests failed",
    )


def test_finished_issues_appear_only_in_a_list_of_all(store: Store) -> None:
    save(store, 1, status="merged")
    save(store, 2)

    assert [issue.number for issue in listed(store)] == [2]
    assert [issue.number for issue in listed(store, ALL)] == [1, 2]


def test_unknown_repository_lists_nothing(store: Store) -> None:
    save(store, 1)

    assert issue_list(store, ListParams(repository="acme/missing")).issues == []


def test_trace_of_a_published_issue(store: Store) -> None:
    save(
        store,
        1,
        status="pr_open",
        pull_request={"number": 7, "url": PULL_REQUEST_URL},
        runs=[
            _run(
                1,
                [_round(1, 1, None), _round(2, 0, False), _round(3)],
                "published",
                "applied",
            )
        ],
    )

    trace = card(store, 1).trace

    assert trace is not None
    assert trace.planning.state == "passed"
    assert [(run.number, run.state, run.outcome) for run in trace.runs] == [
        (1, "passed", "published")
    ]
    assert [
        (step.number, step.state, step.tests, step.review)
        for step in trace.runs[0].rounds
    ] == [
        (1, "failed", "failed", "not_reached"),
        (2, "failed", "passed", "failed"),
        (3, "passed", "passed", "passed"),
    ]
    assert (trace.runs[0].refactor.state, trace.runs[0].refactor.detail) == (
        "passed",
        "applied",
    )
    assert (trace.pull_request.state, trace.pull_request.url) == (
        "passed",
        PULL_REQUEST_URL,
    )


def test_trace_of_a_run_in_progress(store: Store) -> None:
    save(
        store,
        1,
        status="testing",
        runs=[_run(1, [_round(1), _round(2, None, None)], None)],
    )

    trace = card(store, 1).trace

    assert trace is not None
    run = trace.runs[0]
    assert run.state == "running"
    assert [(step.state, step.tests, step.review) for step in run.rounds] == [
        ("passed", "passed", "passed"),
        ("running", "running", "not_reached"),
    ]
    assert run.refactor.state == "not_reached"
    assert trace.pull_request.state == "not_reached"


def test_trace_of_a_round_whose_review_runs(store: Store) -> None:
    save(store, 1, status="reviewing", runs=[_run(1, [_round(1, 0, None)], None)])

    trace = card(store, 1).trace

    assert trace is not None
    assert [(step.state, step.tests, step.review) for step in trace.runs[0].rounds] == [
        ("running", "passed", "running")
    ]


def test_trace_of_a_failed_and_a_dead_run(store: Store) -> None:
    save(
        store,
        1,
        status="failed",
        runs=[
            _run(1, [_round(1, 1, None)], "failed", "reverted"),
            _run(2, [_round(1, None, None)], None),
        ],
    )

    trace = card(store, 1).trace

    assert trace is not None
    assert [(run.state, run.outcome) for run in trace.runs] == [
        ("failed", "failed"),
        ("failed", None),
    ]
    assert trace.runs[0].refactor.state == "failed"
    assert [(step.state, step.tests) for step in trace.runs[1].rounds] == [
        ("failed", "not_reached")
    ]


def test_refactor_in_progress_runs(store: Store) -> None:
    save(store, 1, status="refactoring", runs=[_run(1, [_round(1)], None, None)])

    trace = card(store, 1).trace

    assert trace is not None
    assert trace.runs[0].refactor.state == "running"


@pytest.mark.parametrize(
    ("fields", "state"),
    [
        ({"status": "new", "planning": []}, "not_reached"),
        ({"status": "planned", "planning": []}, "passed"),
        ({"status": "failed", "planning": [_planning(finished_at=None)]}, "running"),
        ({"status": "failed", "planning": [_planning()]}, "failed"),
        ({"status": "pr_open", "planning": [_planning(limit="steps")]}, "failed"),
        ({"status": "planned"}, "passed"),
    ],
)
def test_planning_step(store: Store, fields: dict[str, Any], state: str) -> None:
    save(store, 1, **fields)

    trace = card(store, 1).trace

    assert trace is not None
    assert trace.planning.state == state


@pytest.mark.parametrize(
    ("status", "state"),
    [("publishing", "running"), ("merged", "passed"), ("closed", "failed")],
)
def test_pull_request_step(store: Store, status: str, state: str) -> None:
    fields: dict[str, Any] = {"status": status}
    if status != "publishing":
        fields["pull_request"] = {"number": 7, "url": PULL_REQUEST_URL}
    save(store, 1, **fields)

    trace = card(store, 1).trace

    assert trace is not None
    assert trace.pull_request.state == state


@pytest.mark.parametrize(
    "log",
    [
        {"version": LOG_VERSION + 1, "status": "planned"},
        {"version": LOG_VERSION, "status": 3},
        {
            "version": LOG_VERSION,
            "status": "planned",
            "runs": [{"run": 1, "rounds": 3}],
        },
        {"version": LOG_VERSION, "status": "planned", "pull_request": {"url": 7}},
    ],
)
def test_bad_log_is_an_error_card_that_spares_the_others(
    store: Store, log: dict[str, Any]
) -> None:
    store.save_log(IssueReference.from_slug("acme/widgets", 1, GITHUB_COM), log)
    save(store, 2)

    broken, fine = listed(store)

    assert broken.number == 1
    assert broken.error
    assert broken.url == ISSUE_URL.format(number=1)
    assert broken.trace is None
    assert fine.error is None


def test_missing_log_is_an_error_card(store: Store) -> None:
    store.save_plan(IssueReference.from_slug("acme/widgets", 1, GITHUB_COM), "# Plan")

    assert card(store, 1).error == "The log is missing."


def test_no_database_is_an_empty_sidebar_and_stays_absent(tmp_path: Path) -> None:
    store = open_store(tmp_path / "workspace")

    assert api.sidebar(store) == api.Sidebar(entries=[])
    assert issue_list(store, ListParams()).issues == []
    assert not store.exists()
    assert not (tmp_path / "workspace").exists()


def test_schema_change_is_a_page_wide_error(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    save(store, 1)

    def changed(*_: object, **__: object) -> None:
        raise SchemaChangedError("wonka.db has schema revision 9.")

    monkeypatch.setattr(store, "summaries", changed)
    monkeypatch.setattr(store, "count_summaries", changed)

    sidebar = api.sidebar(store)
    view = issue_list(store, ListParams(repository="acme/widgets"))

    assert sidebar.entries == []
    assert sidebar.error == "wonka.db has schema revision 9. Restart the dashboard."
    assert view.error == sidebar.error
    assert view.issues == []

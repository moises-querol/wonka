from __future__ import annotations

from datetime import date

from wonka.git import GITHUB_COM, IssueReference
from wonka.store import RunUsage, Store
from wonka.workspace.log import LOG_VERSION

WIDGETS = IssueReference("acme", "widgets", 7)
GADGETS = IssueReference("acme", "gadgets", 3)


def _run(number: int, started_at: str | None, usage: dict[str, int]) -> dict:
    return {
        "run": number,
        "trigger": "label",
        "started_at": started_at,
        "finished_at": None,
        "outcome": None,
        "rounds": [{"round": 1, "model": "opus", "usage": usage}],
        "model_calls": [],
    }


def _save(store: Store, issue: IssueReference, runs: list[dict], **log: object) -> None:
    store.save_log(
        issue,
        {
            "version": LOG_VERSION,
            "repository": issue.slug,
            "issue": {"url": "u", "number": issue.number, "title": "T"},
            "status": "implementing",
            "runs": runs,
            **log,
        },
    )


def test_runs_since_reads_each_run_from_its_day_with_its_repository(
    store: Store,
) -> None:
    _save(
        store,
        WIDGETS,
        [
            _run(1, "2026-11-30T23:59:59+00:00", {"input_tokens": 1}),
            _run(2, "2026-12-01T00:00:00+00:00", {"input_tokens": 2}),
            _run(3, None, {"input_tokens": 3}),
        ],
    )
    _save(store, GADGETS, [_run(1, "2026-12-02T08:00:00+00:00", {"output_tokens": 4})])

    found = store.runs_since(date(2026, 12, 1))

    assert [(run.day, run.slug) for run in found] == [
        ("2026-12-01", "acme/widgets"),
        ("2026-12-02", "acme/gadgets"),
    ]
    assert found[0] == RunUsage(
        day="2026-12-01",
        slug="acme/widgets",
        body={
            "rounds": [{"round": 1, "model": "opus", "usage": {"input_tokens": 2}}],
            "model_calls": [],
            "finished_at": None,
            "outcome": None,
        },
    )


def test_runs_since_is_empty_without_runs(store: Store) -> None:
    assert store.runs_since(date(2026, 1, 1)) == []


def test_daily_spend_names_each_repository_that_spent_that_day(
    store: Store,
) -> None:
    store.add_daily_tokens("acme/widgets", date(2026, 12, 8), 1200)
    store.add_daily_tokens("acme/widgets", date(2026, 12, 8), 300)
    store.add_daily_tokens("acme/gadgets", date(2026, 12, 8), 50)
    store.add_daily_tokens("acme/gadgets", date(2026, 12, 7), 9999)

    assert store.daily_spend(date(2026, 12, 8)) == {
        "acme/gadgets": 50,
        "acme/widgets": 1500,
    }
    assert store.daily_tokens("acme/widgets", date(2026, 12, 8)) == 1500
    assert store.daily_spend(date(2026, 12, 9)) == {}


def test_held_issues_lists_only_those_held_now(store: Store) -> None:
    with store.hold(GADGETS):
        pass
    assert store.held_issues() == []

    with store.hold(WIDGETS):
        assert store.held_issues() == [IssueReference("acme", "widgets", 7, GITHUB_COM)]


def test_last_step_reads_the_logged_step(store: Store) -> None:
    step = {"step": "implementing", "started_at": "2026-12-08T10:00:00+00:00"}
    _save(store, WIDGETS, [], last_step=step)
    _save(store, GADGETS, [])

    assert store.last_step(WIDGETS) == step
    assert store.last_step(GADGETS) is None
    assert store.last_step(IssueReference("acme", "widgets", 99)) is None

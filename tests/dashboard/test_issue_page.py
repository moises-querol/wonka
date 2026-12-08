from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from helpers import PULL_REQUEST_URL

from wonka.dashboard.issue import IssuePage, issue_page
from wonka.git import GITHUB_COM, IssueReference
from wonka.store import SchemaChangedError, Store, open_store
from wonka.workspace.log import LOG_VERSION

ISSUE = IssueReference.from_slug("acme/widgets", 7, GITHUB_COM)
PLAN = (
    "Intro.\n## Summary\nAdd <b>bold</b> parsing.\n"
    "## Acceptance criteria\n- It parses.\n"
)
USAGE = {"input_tokens": 100, "output_tokens": 20}


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return open_store(tmp_path / "workspace")


def _agent(**fields: Any) -> dict[str, Any]:
    return {
        "tool_calls": [{"tool": "read_file", "path": "a.py", "turn": 1}],
        "usage": USAGE,
        "started_at": "2026-12-01T10:00:00+00:00",
        "finished_at": "2026-12-01T10:02:00+00:00",
        **fields,
    }


def _round(number: int, exit_code: int, passed: bool) -> dict[str, Any]:
    return _agent(
        round=number,
        input="plan",
        model="m",
        report=f"Round {number} report.",
        tests={"exit_code": exit_code, "output_tail": "1 failed" * exit_code},
        review=_agent(
            model="m",
            passed=passed,
            criteria=[{"criterion": "It parses.", "met": passed, "evidence": "e"}],
        ),
    )


def _log(**fields: Any) -> dict[str, Any]:
    return {
        "version": LOG_VERSION,
        "repository": "acme/widgets",
        "issue": {"url": ISSUE.url, "number": 7, "title": "Parse bold"},
        "branch": "wonka/7",
        "status": "pr_open",
        "updated_at": "2026-12-01T11:00:00+00:00",
        "planning": [_agent(model="m")],
        "pull_request": {"number": 9, "url": PULL_REQUEST_URL},
        "runs": [
            {
                "run": 1,
                "trigger": "plan",
                "started_at": "2026-12-01T10:00:00+00:00",
                "finished_at": "2026-12-01T10:30:00+00:00",
                "outcome": "published",
                "rounds": [_round(1, 1, False), _round(2, 0, True)],
                "model_calls": [],
            }
        ],
        **fields,
    }


def _page(store: Store, log: dict[str, Any] | None, plan: str | None) -> IssuePage:
    if log is not None:
        store.save_log(ISSUE, log)
    if plan is not None:
        store.save_plan(ISSUE, plan)
    page = issue_page(store, "acme/widgets", 7)
    assert page is not None
    return page


def test_passed_issue_shows_its_header_plan_runs_and_totals(store: Store) -> None:
    page = _page(store, _log(), PLAN)

    assert (page.log_error, page.plan_error, page.error) == (None, None, None)
    assert (page.card.title, page.card.status, page.card.pull_request_url) == (
        "Parse bold",
        "pr_open",
        PULL_REQUEST_URL,
    )
    assert page.plan is not None
    assert page.plan.preamble == "Intro.\n"
    assert [(s.title, s.body) for s in page.plan.sections] == [
        ("Summary", "Add <b>bold</b> parsing.\n"),
        ("Acceptance criteria", "- It parses.\n"),
    ]
    assert page.plan.refusal is None
    assert page.totals is not None
    # Planning, two rounds and two reviews used the same tokens each.
    assert (page.totals.tokens.input, page.totals.tokens.output) == (500, 100)
    assert page.totals.seconds == 120 + 1800
    assert page.log is not None
    [run] = page.log.runs
    assert (run.tokens.input, run.seconds, run.outcome) == (400, 1800, "published")
    assert page.raw_log is not None
    assert page.raw_log["branch"] == "wonka/7"


def test_failed_round_keeps_its_tests_report_review_and_tool_calls(
    store: Store,
) -> None:
    page = _page(store, _log(), PLAN)

    assert page.log is not None
    failed = page.log.runs[0].rounds[0]
    assert failed.report == "Round 1 report."
    assert failed.tests is not None
    assert (failed.tests.exit_code, failed.tests.output_tail) == (1, "1 failed")
    assert failed.review is not None
    assert [(c.criterion, c.met) for c in failed.review.criteria] == [
        ("It parses.", False)
    ]
    assert failed.tool_calls == [{"tool": "read_file", "path": "a.py", "turn": 1}]
    assert (failed.tokens.input, failed.seconds) == (100, 120)
    assert page.card.trace is not None
    assert [r.state for r in page.card.trace.runs[0].rounds] == ["failed", "passed"]


def test_refusal_shows_why(store: Store) -> None:
    page = _page(
        store, _log(status="failed", runs=[]), "## Refused\nIt asks for two things.\n"
    )

    assert page.plan is not None
    assert page.plan.refusal == "It asks for two things."
    assert page.card.status == "failed"


def test_missing_plan_says_so_and_keeps_the_log(store: Store) -> None:
    page = _page(store, _log(), None)

    assert page.plan is None
    assert page.plan_error == "No plan is stored for this issue."
    assert page.log is not None
    assert page.log_error is None


def test_unreadable_plan_says_so_and_keeps_the_log(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save_log(ISSUE, _log())

    def broken(issue: IssueReference) -> str:
        raise ValueError("The plan is not JSON.")

    monkeypatch.setattr(store, "plan", broken)
    page = issue_page(store, "acme/widgets", 7)

    assert page is not None
    assert page.plan_error == "The plan is unreadable: The plan is not JSON."
    assert page.log is not None


@pytest.mark.parametrize(
    ("fields", "error"),
    [
        ({"version": LOG_VERSION + 1}, "has log version"),
        ({"runs": [{"run": 1, "rounds": 3}]}, "The log is unreadable"),
        ({"code_steps": [{"step": "install"}]}, "code_steps"),
        (
            {"updated_at": "yesterday", "last_step": {"step": "x", "started_at": "no"}},
            ("started_at"),
        ),
    ],
)
def test_bad_log_says_what_is_wrong_and_keeps_the_plan_and_raw_log(
    store: Store, fields: dict[str, Any], error: str
) -> None:
    page = _page(store, _log(**fields), PLAN)

    assert page.log is None
    assert page.log_error is not None
    assert error in page.log_error
    assert page.card.error is not None or page.card.trace is not None
    assert page.plan is not None
    assert page.raw_log is not None


def test_issue_with_only_a_plan_says_the_log_is_missing(store: Store) -> None:
    page = _page(store, None, PLAN)

    assert page.log is None
    assert page.log_error == "The log is missing."
    assert page.card.error == "The log is missing."
    assert page.plan is not None


def test_issue_the_store_does_not_hold_is_none(store: Store) -> None:
    assert issue_page(store, "acme/widgets", 7) is None
    assert not store.exists()
    store.save_log(ISSUE, _log())
    assert issue_page(store, "acme/widgets", 8) is None
    assert issue_page(store, "acme/gadgets", 7) is None


def test_earlier_attempt_is_read_like_the_current_one(store: Store) -> None:
    earlier = {"status": "failed", "planning": [_agent(model="old")], "notice": "n"}
    page = _page(store, _log(superseded_work=earlier), PLAN)

    assert page.log is not None
    assert page.log.superseded_work is not None
    assert page.log.superseded_work.notice == "n"
    assert page.log.superseded_work.planning[0].tokens.input == 100


def test_schema_change_stops_the_page(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.save_log(ISSUE, _log())

    def changed(slug: str | None = None) -> list[tuple[str, int]]:
        raise SchemaChangedError("wonka.db has schema revision 9.")

    monkeypatch.setattr(store, "issues", changed)
    page = issue_page(store, "acme/widgets", 7)

    assert page is not None
    assert page.error == "wonka.db has schema revision 9. Restart the dashboard."
    assert page.log is None

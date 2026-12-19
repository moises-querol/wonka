"""The waiting issues: the unfinished ones a person is asked to act on."""

from __future__ import annotations

from typing import Any

from wonka.git import GitHubHost, IssueReference
from wonka.store import Store, WaitingIssue
from wonka.store.sqlite import SQLiteStore

WAITING = {
    "situation": "attention",
    "phase": "Stopped: the work did not finish",
    "next_step": "Comment on the draft pull request.",
    "since": "2026-12-01T10:00:00+00:00",
}


def _save(store: Store, slug: str, number: int, **fields: Any) -> None:
    owner, name = slug.split("/")
    log = {"version": 1, "status": "implementing", **fields}
    store.save_log(IssueReference(owner, name, number), log)


def test_each_unfinished_waiting_issue_holds_what_its_log_records(
    store: Store,
) -> None:
    _save(
        store,
        "acme/widgets",
        2,
        issue={"title": "Fix it", "url": "https://github.com/acme/widgets/issues/2"},
        pull_request={"number": 9, "url": "https://github.com/acme/widgets/pull/9"},
        waiting=WAITING,
    )
    _save(store, "acme/gadgets", 2, waiting={"situation": "refused"})
    _save(store, "acme/gadgets", 1, waiting=WAITING, version=2)

    assert store.waiting_issues() == [
        WaitingIssue(
            slug="acme/gadgets",
            number=1,
            title=None,
            situation="attention",
            phase=WAITING["phase"],
            next_step=WAITING["next_step"],
            since=WAITING["since"],
            issue_url=None,
            pull_request_url=None,
            log_version=2,
        ),
        WaitingIssue(
            slug="acme/widgets",
            number=2,
            title="Fix it",
            situation="attention",
            phase=WAITING["phase"],
            next_step=WAITING["next_step"],
            since=WAITING["since"],
            issue_url="https://github.com/acme/widgets/issues/2",
            pull_request_url="https://github.com/acme/widgets/pull/9",
            log_version=1,
        ),
        WaitingIssue(
            slug="acme/gadgets",
            number=2,
            title=None,
            situation="refused",
            phase=None,
            next_step=None,
            since=None,
            issue_url=None,
            pull_request_url=None,
            log_version=1,
        ),
    ]


def test_an_issue_that_finished_or_goes_on_waits_no_more(store: Store) -> None:
    _save(store, "acme/widgets", 1, waiting=WAITING)
    _save(store, "acme/widgets", 2, waiting=WAITING, status="merged")
    _save(store, "acme/widgets", 3, waiting=None)
    _save(store, "acme/widgets", 4)
    store.save_plan(IssueReference("acme", "widgets", 5), "# Plan")

    assert [issue.number for issue in store.waiting_issues()] == [1]

    _save(store, "acme/widgets", 1, waiting=None)

    assert store.waiting_issues() == []


def test_waiting_issues_name_none_of_another_host(store: Store) -> None:
    _save(store, "acme/widgets", 1, waiting=WAITING)
    assert isinstance(store, SQLiteStore)
    other = SQLiteStore(store.path, GitHubHost("https://github.example.com"))

    assert other.waiting_issues() == []


def test_waiting_issues_scan_only_the_unfinished_ones(store: Store) -> None:
    """Most issues finished long ago; the read stays in their partial index."""
    _save(store, "acme/widgets", 1, waiting=WAITING)
    assert isinstance(store, SQLiteStore)
    statements: list[str] = []
    connection = store._connection()
    connection.set_trace_callback(statements.append)
    try:
        store.waiting_issues()
    finally:
        connection.set_trace_callback(None)

    (statement,) = [each for each in statements if "FROM issues" in each]
    plan = " / ".join(
        str(row[3]) for row in connection.execute(f"EXPLAIN QUERY PLAN {statement}")
    )
    assert "USING INDEX issues_unfinished" in plan, plan

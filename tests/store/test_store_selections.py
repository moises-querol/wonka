"""The store's reads that select issues by their columns, reading no log."""

from __future__ import annotations

from datetime import UTC, datetime

from wonka.git import GitHubHost, IssueReference
from wonka.store import Store

ISSUE = IssueReference("acme", "widgets", 42)
CHILD = IssueReference("acme", "widgets", 43)
PLANNED = IssueReference("acme", "widgets", 44)
MERGED = IssueReference("acme", "widgets", 7)
GADGET = IssueReference("acme", "gadgets", 3)
OLD = "2026-01-01T00:00:00+00:00"
NEW = "2026-03-01T00:00:00+00:00"


def _stored(store: Store) -> None:
    store.save_log(ISSUE, {"status": "implementing", "updated_at": OLD})
    store.save_plan(PLANNED, "# Plan\n")
    store.save_log(MERGED, {"status": "merged", "updated_at": OLD})
    store.save_log(GADGET, {"status": "closed", "updated_at": NEW})
    store.save_log(CHILD, {"status": "new", "updated_at": NEW})
    store.forget(CHILD)


def test_the_unfinished_issues_are_those_with_a_log_or_plan_not_finished(
    store: Store,
) -> None:
    _stored(store)
    store.save_log(GADGET, {"status": "pr_open"})

    assert store.unfinished() == [
        ("acme/gadgets", 3),
        ("acme/widgets", 42),
        ("acme/widgets", 44),
    ]
    assert store.unfinished("acme/widgets") == [
        ("acme/widgets", 42),
        ("acme/widgets", 44),
    ]
    assert store.unfinished("acme/tracker") == []


def test_the_finished_issues_are_chosen_by_their_last_update(store: Store) -> None:
    _stored(store)

    assert store.finished() == [("acme/gadgets", 3), ("acme/widgets", 7)]
    # At or before the moment, which counts in UTC.
    assert store.finished(datetime(2026, 1, 1, tzinfo=UTC)) == [("acme/widgets", 7)]
    assert store.finished(datetime(2025, 12, 31, 23, 59, tzinfo=UTC)) == []
    assert store.finished(datetime(2026, 3, 2, tzinfo=UTC)) == [
        ("acme/gadgets", 3),
        ("acme/widgets", 7),
    ]


def test_an_issue_s_parent_is_the_one_set_for_it(store: Store) -> None:
    other = IssueReference("acme", "gadgets", 9)
    store.set_parent(CHILD, ISSUE)
    store.set_parent(other, ISSUE)

    assert store.parent(CHILD) == ISSUE
    assert store.parent(other) == ISSUE
    assert store.parent(ISSUE) is None
    assert store.parent(MERGED) is None


def test_the_parent_is_on_the_host_of_the_issue_asked_about(store: Store) -> None:
    host = GitHubHost("https://github.example.com")
    child = IssueReference("acme", "widgets", 43, host)
    store.set_parent(child, IssueReference("acme", "widgets", 42, host))

    parent = store.parent(child)

    assert parent == IssueReference("acme", "widgets", 42, host)

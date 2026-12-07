from __future__ import annotations

import pytest

from wonka.git import IssueReference
from wonka.store import HistoryRow, Store

ROW = HistoryRow(
    slug="acme/widgets",
    number=7,
    model="anthropic:claude",
    tokens=3_000_000,
    outcome="merged",
    planned_size="M",
    measured_size="L",
    toolchains=("node", "python"),
    runs=2,
    working_seconds=1_200,
    review_rounds=1,
    pull_request=12,
    issue_opened_at="2026-01-01T00:00:00+00:00",
    started_at="2026-01-02T00:00:00+00:00",
    pull_request_opened_at="2026-01-02T00:20:00+00:00",
    ended_at="2026-01-03T00:00:00+00:00",
)


def test_a_new_store_has_no_history(store: Store) -> None:
    assert store.history("acme") == []


def test_a_row_reads_back_with_every_field(store: Store) -> None:
    bare = HistoryRow("acme/widgets", 8, "openai:gpt", 10, "closed")

    store.add_history([ROW, bare])

    assert store.history("acme") == [ROW, bare]


def test_history_lists_every_repository_of_the_owner_only(store: Store) -> None:
    gadgets = HistoryRow("acme/gadgets", 1, "openai:gpt", 5, "merged")
    other = HistoryRow("other/widgets", 1, "openai:gpt", 5, "merged")
    second_model = HistoryRow("acme/widgets", 7, "openai:gpt", 9, "merged")

    store.add_history([ROW, other, second_model, gadgets])

    assert store.history("acme") == [gadgets, ROW, second_model]
    assert store.history("other") == [other]


def test_adding_a_row_again_replaces_it(store: Store) -> None:
    store.add_history([ROW])
    newer = HistoryRow("acme/widgets", 7, "anthropic:claude", 4, "closed")

    store.add_history([newer])

    assert store.history("acme") == [newer]


def test_history_outlives_forgetting_the_issue(store: Store) -> None:
    issue = IssueReference("acme", "widgets", 7)
    store.save_log(issue, {"status": "merged"})
    store.add_history([ROW])

    store.forget(issue)

    assert store.log(issue) is None
    assert store.history("acme") == [ROW]


def test_a_negative_count_is_refused_naming_the_issue_and_model(
    store: Store,
) -> None:
    broken = HistoryRow("acme/widgets", 9, "openai:gpt", -1, "merged")

    with pytest.raises(ValueError, match=r"acme/widgets#9 for openai:gpt"):
        store.add_history([ROW, broken])

    assert store.history("acme") == []

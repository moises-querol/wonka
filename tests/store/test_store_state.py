from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from helpers import spend

from wonka.git import IssueReference
from wonka.store import Outage, Store, UsageGroup, UsageRow

SLUG = "acme/widgets"
DAY = date(2026, 1, 1)
ISSUE = IssueReference("acme", "widgets", 42)


def _row(
    hour: str, role: str = "implement", model: str = "m", **counts: int
) -> UsageRow:
    return UsageRow(hour, role, model, "high", **counts)


def test_a_repository_has_no_baseline_until_one_is_saved(store: Store) -> None:
    assert store.baseline(SLUG) is None

    store.save_baseline(SLUG, "abc123")
    store.save_baseline(SLUG, "def456")

    assert store.baseline(SLUG) == "def456"
    assert store.baseline("acme/gadgets") is None


def test_a_days_tokens_add_up_over_hours_and_issues(store: Store) -> None:
    assert store.daily_tokens(SLUG, DAY) == 0

    store.save_usage(
        ISSUE,
        SLUG,
        [
            _row("2026-01-01T00", input=1, cache_read=20, reasoning=7),
            _row("2026-01-01T23", output=300, cache_write=4000),
            _row("2026-01-02T00", input=5),
        ],
    )
    spend(store, SLUG, DAY, 50_000)

    assert store.daily_tokens(SLUG, DAY) == 54_321
    assert store.daily_tokens(SLUG, date(2026, 1, 2)) == 5
    assert store.daily_tokens("acme/gadgets", DAY) == 0


def test_saving_usage_again_sets_its_hours_and_keeps_the_others(store: Store) -> None:
    store.save_usage(ISSUE, SLUG, [_row("2026-01-01T01", input=10)])
    store.save_usage(ISSUE, SLUG, [_row("2026-01-01T02", input=3)])
    store.save_usage(ISSUE, SLUG, [_row("2026-01-01T02", input=4)])
    store.save_usage(ISSUE, SLUG, [])

    assert store.daily_tokens(SLUG, DAY) == 14


def test_usage_counts_for_the_repository_the_issue_changes(store: Store) -> None:
    store.save_usage(ISSUE, SLUG, [_row("2026-01-01T01", input=10)])
    store.save_usage(ISSUE, "acme/gadgets", [_row("2026-01-01T01", input=10)])

    assert store.daily_tokens(SLUG, DAY) == 0
    (total,) = store.usage(DAY, "issue")
    assert (total.repository, total.label) == ("acme/gadgets", "acme/widgets#42")


def test_usage_outlives_its_issue(store: Store) -> None:
    store.save_log(ISSUE, {"status": "merged"})
    store.save_usage(ISSUE, SLUG, [_row("2026-01-01T01", input=10)])

    store.forget(ISSUE)

    assert store.daily_tokens(SLUG, DAY) == 10


@pytest.mark.parametrize(
    ("group", "expected"),
    [
        ("day", [("2026-01-02", 1), ("2026-01-01", 60)]),
        ("hour", [("2026-01-02T00", 1), ("2026-01-01T09", 20), ("2026-01-01T08", 40)]),
        ("model", [("m", 41), ("other", 20)]),
        ("role", [("plan", 40), ("implement", 21)]),
        ("issue", [("acme/widgets#42", 61)]),
    ],
)
def test_usage_is_added_up_by_group(
    store: Store, group: UsageGroup, expected: list[tuple[str, int]]
) -> None:
    store.save_usage(
        ISSUE,
        SLUG,
        [
            _row("2025-12-31T23", input=999),
            _row("2026-01-01T08", role="plan", input=40),
            _row("2026-01-01T09", model="other", input=20),
            _row("2026-01-02T00", input=1),
        ],
    )

    found = store.usage(DAY, group)

    assert [(total.label, total.tokens) for total in found] == expected


def test_no_outage_is_under_way_in_a_new_store(store: Store) -> None:
    assert store.outages() == []


def test_an_outage_keeps_its_first_record_until_it_ends(store: Store) -> None:
    first = Outage("openai:gpt", "2026-01-01T00:00:00+00:00", "out_of_credit", "402")

    store.record_outage(first)
    store.record_outage(Outage("openai:gpt", "2026-01-02T00:00:00+00:00"))

    assert store.outages() == [first]
    store.end_outage("openai:gpt")
    assert store.outages() == []
    store.end_outage("openai:gpt")
    assert store.outages() == []


def test_outages_are_kept_per_model(store: Store) -> None:
    gpt = Outage("openai:gpt", "2026-01-02T00:00:00+00:00")
    claude = Outage("anthropic:claude", "2026-01-01T00:00:00+00:00", "rate_limited")

    store.record_outage(gpt)
    store.record_outage(claude)

    assert store.outages() == [claude, gpt]
    store.end_outage("anthropic:claude")
    assert store.outages() == [gpt]


def test_an_outage_detail_has_its_credentials_redacted(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret = "sk-test-0123456789abcdef0123456789"
    monkeypatch.setenv("OPENAI_API_KEY", secret)

    store.record_outage(
        Outage("openai:gpt", "2026-01-01T00:00:00+00:00", detail=f"key {secret} spent")
    )

    (outage,) = store.outages()
    assert outage.detail is not None
    assert secret not in outage.detail


def test_optimizing_keeps_every_value(store: Store) -> None:
    store.optimize()  # Before anything is stored too.
    store.save_baseline(SLUG, "abc123")
    spend(store, SLUG, DAY, 120)

    store.optimize()

    assert store.baseline(SLUG) == "abc123"
    assert store.daily_tokens(SLUG, DAY) == 120


def test_a_store_exists_once_used_and_asking_creates_nothing(store: Store) -> None:
    assert not store.exists()
    assert not store.exists()

    store.save_baseline(SLUG, "abc123")

    assert store.exists()


def test_a_message_is_new_unless_it_is_among_the_last_ones_on_its_subject(
    store: Store,
) -> None:
    assert store.record_messages("issue 1", ["waits"]) == {"waits"}
    assert store.record_messages("issue 1", ["waits"]) == set()
    assert store.record_messages("issue 2", ["waits"]) == {"waits"}
    assert store.record_messages("issue 1", ["waits", "fails"]) == {"fails"}
    assert store.record_messages("issue 1", ["fails"]) == set()
    assert store.record_messages("issue 1", ["waits"]) == {"waits"}

    store.record_messages("issue 1", [])

    assert store.record_messages("issue 1", ["waits"]) == {"waits"}
    assert store.record_messages("issue 2", ["waits"]) == set()


def test_the_last_pass_is_kept_in_utc_and_replaced_by_the_next(store: Store) -> None:
    assert store.last_pass() is None
    noon = datetime(2026, 12, 19, 12, tzinfo=timezone(timedelta(hours=1)))

    store.record_pass(noon)
    assert store.last_pass() == "2026-12-19T11:00:00+00:00"

    store.record_pass(noon + timedelta(minutes=5))
    assert store.last_pass() == "2026-12-19T11:05:00+00:00"


def test_the_last_clean_is_kept_apart_from_the_last_pass(store: Store) -> None:
    assert store.last_clean() is None
    noon = datetime(2026, 12, 22, 12, tzinfo=timezone(timedelta(hours=1)))

    store.record_clean(noon)
    store.record_clean(noon + timedelta(minutes=5))

    assert store.last_clean() == "2026-12-22T11:05:00+00:00"
    assert store.last_pass() is None

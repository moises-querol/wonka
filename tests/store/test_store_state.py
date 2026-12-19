from __future__ import annotations

from datetime import date

import pytest

from wonka.store import DayTokens, Outage, Store

SLUG = "acme/widgets"
DAY = date(2026, 1, 1)


def test_a_repository_has_no_baseline_until_one_is_saved(store: Store) -> None:
    assert store.baseline(SLUG) is None

    store.save_baseline(SLUG, "abc123")
    store.save_baseline(SLUG, "def456")

    assert store.baseline(SLUG) == "def456"
    assert store.baseline("acme/gadgets") is None


def test_daily_tokens_add_up_per_repository_and_day(store: Store) -> None:
    assert store.daily_tokens(SLUG, DAY) == 0

    store.add_daily_tokens(SLUG, DAY, 120)
    store.add_daily_tokens(SLUG, DAY, 30)
    store.add_daily_tokens(SLUG, date(2026, 1, 2), 5)

    assert store.daily_tokens(SLUG, DAY) == 150
    assert store.daily_tokens(SLUG, date(2026, 1, 2)) == 5
    assert store.daily_tokens("acme/gadgets", DAY) == 0


def test_negative_tokens_are_refused_naming_the_repository_and_day(
    store: Store,
) -> None:
    store.add_daily_tokens(SLUG, DAY, 10)

    with pytest.raises(ValueError, match=r"-5 tokens .* acme/widgets on 2026-01-01"):
        store.add_daily_tokens(SLUG, DAY, -5)

    assert store.daily_tokens(SLUG, DAY) == 10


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
    store.add_daily_tokens(SLUG, DAY, 120)

    store.optimize()

    assert store.baseline(SLUG) == "abc123"
    assert store.daily_tokens(SLUG, DAY) == 120


def test_a_store_exists_once_used_and_asking_creates_nothing(store: Store) -> None:
    assert not store.exists()
    assert not store.exists()

    store.save_baseline(SLUG, "abc123")

    assert store.exists()


def test_a_message_is_new_until_it_is_the_last_one_on_its_subject(
    store: Store,
) -> None:
    assert store.record_message("issue 1", "waits")
    assert not store.record_message("issue 1", "waits")
    assert store.record_message("issue 2", "waits")
    assert store.record_message("issue 1", "blocked")
    assert store.record_message("issue 1", "waits")

    store.forget_message("issue 1")

    assert store.record_message("issue 1", "waits")
    assert not store.record_message("issue 2", "waits")


def test_daily_totals_are_listed_newest_day_first_then_by_repository(
    store: Store,
) -> None:
    later = date(2026, 1, 2)
    store.add_daily_tokens(SLUG, DAY, 10)
    store.add_daily_tokens(SLUG, later, 20)
    store.add_daily_tokens("acme/gadgets", later, 30)
    store.add_daily_tokens("acme/idle", later, 0)

    newest = [DayTokens("acme/gadgets", later, 30), DayTokens(SLUG, later, 20)]
    assert store.daily_tokens_since(later) == newest
    assert store.daily_tokens_since(DAY) == [*newest, DayTokens(SLUG, DAY, 10)]

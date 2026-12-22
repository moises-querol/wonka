from __future__ import annotations

import time
from datetime import date
from pathlib import Path

import pytest
from helpers import spend

from wonka.store import DATABASE, open_store
from wonka.workspace import budget as budget_module
from wonka.workspace.budget import daily_reset, daily_tokens_spent


def test_a_new_utc_day_starts_the_daily_total_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = [date(2026, 1, 1)]
    monkeypatch.setattr(budget_module, "_today", lambda: day[0])
    store = open_store(tmp_path, tmp_path / DATABASE)
    spend(store, "acme/widgets", day[0], 100)
    assert daily_tokens_spent(store, "acme/widgets") == 100
    assert daily_tokens_spent(store, "other/gadgets") == 0

    day[0] = date(2026, 1, 2)

    assert daily_tokens_spent(store, "acme/widgets") == 0


@pytest.mark.parametrize(
    ("zone", "expected"),
    [("UTC", "2026-12-20 00:00 UTC"), ("CET-1", "2026-12-20 01:00 CET")],
)
def test_the_reset_is_the_next_utc_midnight_in_the_hosts_time_zone(
    zone: str, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(budget_module, "_today", lambda: date(2026, 12, 19))
    with monkeypatch.context() as patched:
        patched.setenv("TZ", zone)
        time.tzset()
        reset = daily_reset()
    time.tzset()

    assert reset == expected

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from wonka.store import open_store
from wonka.workspace import budget as budget_module
from wonka.workspace.budget import daily_tokens_spent, record_daily_tokens


def test_daily_tokens_accumulate_per_repository(tmp_path: Path) -> None:
    store = open_store(tmp_path)
    assert daily_tokens_spent(store, "acme/widgets") == 0

    record_daily_tokens(store, "acme/widgets", 120)
    record_daily_tokens(store, "acme/widgets", 30)

    assert daily_tokens_spent(store, "acme/widgets") == 150
    assert daily_tokens_spent(store, "other/gadgets") == 0


def test_a_new_utc_day_starts_the_daily_total_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    day = [date(2026, 1, 1)]
    monkeypatch.setattr(budget_module, "_today", lambda: day[0])
    store = open_store(tmp_path)
    record_daily_tokens(store, "acme/widgets", 100)
    assert daily_tokens_spent(store, "acme/widgets") == 100

    day[0] = date(2026, 1, 2)

    assert daily_tokens_spent(store, "acme/widgets") == 0
    record_daily_tokens(store, "acme/widgets", 25)
    assert daily_tokens_spent(store, "acme/widgets") == 25

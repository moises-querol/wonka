"""The `usage` command: each repository's tokens per UTC day."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from helpers import configure

from wonka import cli
from wonka.store import Store, open_store
from wonka.workspace import budget as budget_module

TODAY = date(2026, 1, 15)
YESTERDAY = date(2026, 1, 14)
LAST_WEEK = date(2026, 1, 8)
HEADER = ["REPOSITORY", "DAY (UTC)", "TOKENS", "LIMIT", "LEFT", "RESETS"]


@pytest.fixture(autouse=True)
def _host_time(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A host an hour ahead of UTC, on the day `TODAY`."""
    monkeypatch.setattr(budget_module, "_today", lambda: TODAY)
    with monkeypatch.context() as patched:
        patched.setenv("TZ", "CET-1")
        time.tzset()
        yield
    time.tzset()


@pytest.fixture
def store(tmp_path: Path) -> Store:
    """Two repositories with tokens today, one of them on earlier days too."""
    store = open_store(tmp_path / "workspace")
    store.add_daily_tokens("acme/widgets", TODAY, 57_547_858)
    store.add_daily_tokens("acme/gadgets", TODAY, 950)
    store.add_daily_tokens("acme/widgets", YESTERDAY, 12_300)
    store.add_daily_tokens("acme/widgets", LAST_WEEK, 5)
    return store


def _table(capsys: pytest.CaptureFixture[str], *options: str) -> list[list[str]]:
    """The printed table, each row split into its filled cells."""
    assert cli.main(["usage", *options]) == 0
    lines = capsys.readouterr().out.splitlines()
    return [re.split(r"\s{3,}", line) for line in lines]


def test_usage_shows_todays_tokens_against_the_limit(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 80_000_000\n")
    resets = "2026-01-16 01:00 CET"

    assert _table(capsys) == [
        HEADER,
        ["acme/gadgets", "2026-01-15", "950", "80.0M", "80.0M", resets],
        ["acme/widgets", "2026-01-15", "57.5M", "80.0M", "22.5M", resets],
    ]


def test_nothing_is_left_once_the_limit_is_passed(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 1000\n")

    _, gadgets, widgets = _table(capsys)

    assert gadgets[3:5] == ["1.0K", "50"]
    assert widgets[3:5] == ["1.0K", "0"]


def test_usage_says_when_there_is_no_limit(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _table(capsys) == [
        HEADER,
        ["acme/gadgets", "2026-01-15", "950", "none"],
        ["acme/widgets", "2026-01-15", "57.5M", "none"],
    ]


@pytest.mark.parametrize(
    ("days", "earlier"),
    [
        ("2", [["acme/widgets", "2026-01-14", "12.3K"]]),
        ("7", [["acme/widgets", "2026-01-14", "12.3K"]]),
        (
            "8",
            [
                ["acme/widgets", "2026-01-14", "12.3K"],
                ["acme/widgets", "2026-01-08", "5"],
            ],
        ),
        (
            "999999999999",
            [
                ["acme/widgets", "2026-01-14", "12.3K"],
                ["acme/widgets", "2026-01-08", "5"],
            ],
        ),
    ],
)
def test_days_adds_earlier_days_newest_first_without_a_limit(
    store: Store,
    capsys: pytest.CaptureFixture[str],
    days: str,
    earlier: list[list[str]],
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 80_000_000\n")

    assert _table(capsys, "--days", days)[3:] == earlier


def test_fewer_days_than_one_are_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["usage", "--days", "0"])

    assert stopped.value.code == 2
    assert "--days: must be a positive integer" in capsys.readouterr().err


def test_json_gives_exact_counts_and_null_for_what_is_empty(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 80_000_000\n")

    assert cli.main(["usage", "--json", "--days", "2"]) == 0

    _, widgets, yesterday = json.loads(capsys.readouterr().out)
    assert widgets == {
        "repository": "acme/widgets",
        "day": "2026-01-15",
        "tokens": 57_547_858,
        "limit": 80_000_000,
        "left": 22_452_142,
        "resets_at": "2026-01-16T01:00:00+01:00",
    }
    assert yesterday == {
        "repository": "acme/widgets",
        "day": "2026-01-14",
        "tokens": 12_300,
        "limit": None,
        "left": None,
        "resets_at": None,
    }


def test_json_has_no_limit_when_none_is_set(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["usage", "--json"]) == 0

    for record in json.loads(capsys.readouterr().out):
        assert (record["limit"], record["left"], record["resets_at"]) == (None,) * 3


@pytest.mark.parametrize(
    ("options", "printed"),
    [
        ([], "No tokens counted today, in UTC.\n"),
        (["--days", "7"], "No tokens counted in the last 7 days, in UTC.\n"),
        (["--json"], "[]\n"),
    ],
)
def test_usage_with_no_tokens_counted(
    capsys: pytest.CaptureFixture[str], options: list[str], printed: str
) -> None:
    assert cli.main(["usage", *options]) == 0

    assert capsys.readouterr().out == printed

"""The `usage` command: what model calls used, and today's limit."""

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
from wonka.git import IssueReference
from wonka.store import DATABASE, Store, UsageRow, open_store
from wonka.workspace import budget as budget_module

TODAY = date(2026, 1, 15)
SMALL = "ollama:small"
LIMIT = "[budget]\nmax_tokens_per_repository_per_day = 80_000_000\n"
COLUMNS = [
    "REQUESTS",
    "INPUT",
    "CACHE READ",
    "CACHE WRITE",
    "OUTPUT",
    "THINKING",
    "CACHE HIT",
    "TOTAL",
]
WIDGETS_TODAY = ["31", "1.0M", "8.0M", "1.0M", "500.0K", "200.0K", "80%", "10.5M"]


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
    """Two repositories used today, one of them on earlier days too."""
    store = open_store(tmp_path / "workspace", tmp_path / "workspace" / DATABASE)
    store.save_usage(
        IssueReference("acme", "widgets", 42),
        "acme/widgets",
        [
            UsageRow(
                "2026-01-15T09",
                "implement",
                "openai:big",
                "high",
                requests=30,
                failed=1,
                seconds=90.5,
                input=999_000,
                output=500_000,
                reasoning=200_000,
                cache_read=8_000_000,
                cache_write=1_000_000,
            ),
            UsageRow("2026-01-15T08", "plan", SMALL, "", requests=1, input=1000),
            UsageRow("2026-01-14T23", "plan", SMALL, "", requests=2, input=50),
            UsageRow("2026-01-08T00", "plan", SMALL, "", requests=3, input=5),
        ],
    )
    store.save_usage(
        IssueReference("acme", "gadgets", 7),
        "acme/gadgets",
        [UsageRow("2026-01-15T09", "plan", "openai:big", "high", requests=1, output=9)],
    )
    return store


def _output(capsys: pytest.CaptureFixture[str], *options: str) -> list[list[str]]:
    """The printed lines, each table row split into its cells."""
    assert cli.main(["usage", *options]) == 0
    lines = capsys.readouterr().out.splitlines()
    return [re.split(r"\s{3,}", line) for line in lines]


def test_usage_shows_todays_tokens_by_kind_and_the_limit(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(LIMIT)

    assert _output(capsys) == [
        ["REPOSITORY", "DAY (UTC)", *COLUMNS],
        ["acme/gadgets", "2026-01-15", "1", "0", "0", "0", "9", "0", "9"],
        ["acme/widgets", "2026-01-15", *WIDGETS_TODAY],
        [""],
        [
            "Today acme/gadgets used 9 of 80.0M tokens, 80.0M left; "
            "the count starts again at 2026-01-16 01:00 CET."
        ],
        [
            "Today acme/widgets used 10.5M of 80.0M tokens, 69.5M left; "
            "the count starts again at 2026-01-16 01:00 CET."
        ],
    ]


def test_nothing_is_left_once_the_limit_is_passed(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 1000\n")

    (last,) = _output(capsys)[-1]

    assert last.startswith("Today acme/widgets used 10.5M of 1.0K tokens, 0 left;")


def test_usage_says_when_there_is_no_limit(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    (last,) = _output(capsys)[-1]

    assert last == "Today acme/widgets used 10.5M tokens; no daily limit is set."


@pytest.mark.parametrize(
    ("group", "header", "labels"),
    [
        ("hour", "HOUR (UTC)", ["2026-01-15 09:00", "2026-01-15 08:00"]),
        ("model", "MODEL", ["openai:big", SMALL]),
        ("role", "ROLE", ["implement", "plan"]),
        ("issue", "ISSUE", ["acme/widgets#42"]),
    ],
)
def test_usage_is_shown_by_group(
    store: Store,
    capsys: pytest.CaptureFixture[str],
    group: str,
    header: str,
    labels: list[str],
) -> None:
    first, *rows = _output(capsys, "--by", group)

    assert first[1] == header
    assert [row[1] for row in rows if row[0] == "acme/widgets"] == labels


@pytest.mark.parametrize(
    ("days", "earlier"),
    [
        ("1", []),
        ("7", ["2026-01-14"]),
        ("8", ["2026-01-14", "2026-01-08"]),
        ("999999999999", ["2026-01-14", "2026-01-08"]),
    ],
)
def test_days_adds_the_earlier_days_newest_first(
    store: Store, capsys: pytest.CaptureFixture[str], days: str, earlier: list[str]
) -> None:
    table = _output(capsys, "--days", days)

    shown = [row[1] for row in table[1:] if row[0] == "acme/widgets"]
    assert shown == ["2026-01-15", *earlier]


def test_fewer_days_than_one_are_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["usage", "--days", "0"])

    assert stopped.value.code == 2
    assert "--days: must be a positive integer" in capsys.readouterr().err


def test_json_gives_exact_counts(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(LIMIT)

    assert cli.main(["usage", "--json", "--by", "model"]) == 0

    found = json.loads(capsys.readouterr().out)
    assert found["usage"][1] == {
        "repository": "acme/widgets",
        "model": "openai:big",
        "requests": 30,
        "failed": 1,
        "seconds": 90.5,
        "input": 999_000,
        "output": 500_000,
        "reasoning": 200_000,
        "cache_read": 8_000_000,
        "cache_write": 1_000_000,
        "tokens": 10_499_000,
    }
    assert found["today"][1] == {
        "repository": "acme/widgets",
        "tokens": 10_500_000,
        "limit": 80_000_000,
        "left": 69_500_000,
        "resets_at": "2026-01-16T01:00:00+01:00",
    }


def test_json_has_no_limit_when_none_is_set(
    store: Store, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["usage", "--json"]) == 0

    for record in json.loads(capsys.readouterr().out)["today"]:
        assert (record["limit"], record["left"]) == (None, None)


@pytest.mark.parametrize(
    ("options", "printed"),
    [
        ([], "No tokens used today, in UTC.\n"),
        (["--days", "7"], "No tokens used in the last 7 days, in UTC.\n"),
    ],
)
def test_usage_with_no_tokens_used(
    capsys: pytest.CaptureFixture[str], options: list[str], printed: str
) -> None:
    assert cli.main(["usage", *options]) == 0
    assert capsys.readouterr().out == printed

    assert cli.main(["usage", "--json", *options]) == 0
    assert json.loads(capsys.readouterr().out) == {"usage": [], "today": []}

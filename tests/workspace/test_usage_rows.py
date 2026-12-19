"""The hourly usage worked out from an issue's log."""

from __future__ import annotations

from typing import cast

from wonka.store import UsageRow
from wonka.workspace.issue import tokens
from wonka.workspace.log import Log
from wonka.workspace.usage import usage_rows

SETTINGS = {"profile": "p", "effort": "high"}


def _usage(
    input: int, output: int, read: int = 0, reasoning: int = 0
) -> dict[str, object]:
    """Token counts as LangChain reports them: `input` holds the cached part."""
    return {
        "m": {
            "input_tokens": input,
            "output_tokens": output,
            "input_token_details": {"cache_read": read},
            "output_token_details": {"reasoning": reasoning},
        }
    }


def _entry(started: str, **fields: object) -> dict[str, object]:
    return {"model": "m", "settings": SETTINGS, "started_at": started, **fields}


def _log(**fields: object) -> Log:
    return cast(Log, {"repository": "acme/widgets", **fields})


def test_requests_count_in_the_utc_hour_they_ended() -> None:
    log = _log(
        planning=[
            _entry(
                "2026-01-01T23:50:00+00:00",
                usage=_usage(300, 30, read=150, reasoning=6),
                requests=[
                    {
                        "input": 100,
                        "output": 10,
                        "cache_read": 50,
                        "reasoning": 2,
                        "seconds": 1.5,
                        "at": "2026-01-01T23:59:59+00:00",
                    },
                    {"failed": "Boom", "seconds": 2.0, "at": "2026-01-02T00:00:01Z"},
                    {
                        "input": 200,
                        "output": 20,
                        "cache_read": 100,
                        "reasoning": 4,
                        "seconds": 3.0,
                        "at": "2026-01-02T01:30:00+01:00",
                    },
                ],
            )
        ]
    )

    assert usage_rows(log) == [
        UsageRow(
            "2026-01-01T23",
            "plan",
            "m",
            "high",
            requests=1,
            seconds=1.5,
            input=50,
            output=10,
            reasoning=2,
            cache_read=50,
        ),
        UsageRow(
            "2026-01-02T00",
            "plan",
            "m",
            "high",
            requests=1,
            failed=1,
            seconds=5.0,
            input=100,
            output=20,
            reasoning=4,
            cache_read=100,
        ),
    ]


def test_what_the_requests_do_not_hold_counts_when_the_entry_started() -> None:
    log = _log(
        planning=[
            _entry(
                "2026-01-01T08:00:00+00:00",
                usage=_usage(100, 10, reasoning=5),
                requests=[
                    {"input": 40, "output": 4, "at": "2026-01-01T09:00:00+00:00"},
                    {"input": 20, "output": 2, "seconds": 1.0},
                ],
            )
        ]
    )

    started, later = usage_rows(log)

    assert (started.hour, started.input, started.output) == ("2026-01-01T08", 60, 6)
    assert (started.requests, started.reasoning) == (1, 5)
    assert (later.hour, later.input, later.output) == ("2026-01-01T09", 40, 4)


def test_a_clock_set_back_gives_a_call_no_negative_time() -> None:
    call = _entry(
        "2026-01-01T08:00:00+00:00",
        purpose="commit",
        usage=_usage(1, 0),
        finished_at="2026-01-01T07:00:00+00:00",
    )

    (row,) = usage_rows(_log(model_calls=[call]))

    assert row.seconds == 0


def test_every_role_is_found_and_the_total_is_the_logs() -> None:
    hour = "2026-01-01T08:00:00+00:00"
    log = _log(
        planning=[_entry(hour, usage=_usage(1, 0))],
        runs=[
            {
                "started_at": hour,
                "rounds": [
                    _entry(
                        hour,
                        usage=_usage(2, 0),
                        review=_entry(hour, usage=_usage(4, 0)),
                    )
                ],
                "refactor": _entry(hour, usage=_usage(8, 0)),
                "rebase": [_entry(hour, usage=_usage(16, 0))],
                "model_calls": [
                    _entry(
                        hour,
                        purpose="commit",
                        usage=_usage(32, 0),
                        finished_at="2026-01-01T08:00:07+00:00",
                    ),
                    # A run's start stands in for a call that has none.
                    {"purpose": "reply", "model": "m", "usage": _usage(64, 0)},
                    _entry(hour, purpose="triage", usage={}),
                ],
            }
        ],
    )

    rows = usage_rows(log)

    assert {row.role: row.input for row in rows} == {
        "plan": 1,
        "implement": 2,
        "review": 4,
        "refactor": 8,
        "rebase": 16,
        "commit": 32,
        "reply": 64,
    }
    assert sum(row.tokens for row in rows) == tokens(log).total()
    assert {row.role: row.seconds for row in rows}["commit"] == 7
    assert {row.role: row.effort for row in rows}["reply"] == ""

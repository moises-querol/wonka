from __future__ import annotations

from typing import cast

import pytest
from fake_github import FakeGitHub

from wonka.estimate.history import finished_rows, model_tokens, working_time
from wonka.git import GitHub, IssueReference
from wonka.workspace.log import Log

SLUG = "acme/widgets"
ISSUE = IssueReference("acme", "widgets", 1)


def _log(pull_request: int | None, **fields: object) -> dict[str, object]:
    log: dict[str, object] = {
        "version": 1,
        "repository": SLUG,
        "status": "pr_open",
        "runs": [
            {
                "run": 1,
                "started_at": "2026-01-01T10:00:00+00:00",
                "finished_at": "2026-01-01T10:30:00+00:00",
                "planned": {"size": "S"},
                "rounds": [
                    {
                        "model": "openai:gpt",
                        "usage": {"gpt": {"input_tokens": 70, "output_tokens": 30}},
                    }
                ],
            }
        ],
        **fields,
    }
    if pull_request is not None:
        log["pull_request"] = {"number": pull_request, "url": "https://example/pr"}
    return log


def test_tokens_count_against_the_model_of_their_entry_or_the_one_around_it() -> None:
    log = {
        "runs": [
            {
                "rounds": [
                    {
                        "model": "openai:gpt",
                        "usage": {"gpt": {"input_tokens": 10, "output_tokens": 5}},
                        "review": {
                            "model": "anthropic:claude",
                            "usage": {"claude": {"input_tokens": 3}},
                        },
                        "refactor": {"usage": {"gpt": {"input_tokens": 1}}},
                    }
                ],
                "model_calls": [{"usage": {"x": {"input_tokens": 2}}}],
            }
        ]
    }

    assert model_tokens(cast(Log, log)) == {
        "anthropic:claude": 3,
        "openai:gpt": 16,
        "unknown": 2,
    }


def test_working_time_adds_up_planning_and_runs_from_the_first_start() -> None:
    log = _log(7)
    runs = [
        *cast(list[object], log["runs"]),
        {"started_at": "2026-01-02T10:00:00+00:00"},
    ]
    log.update(
        runs=runs,
        planning=[
            {
                "started_at": "2026-01-01T09:00:00+00:00",
                "finished_at": "2026-01-01T09:10:00+00:00",
            }
        ],
    )

    assert working_time(cast(Log, log)) == (2_400, "2026-01-01T09:00:00+00:00")


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_an_ended_pull_request_gives_one_row_per_model(
    github: FakeGitHub, state: str
) -> None:
    github.pull_request_states[11] = state

    [row] = finished_rows(cast(GitHub, github), ISSUE, cast(Log, _log(11)), None)

    assert (row.slug, row.number, row.model, row.outcome) == (
        SLUG,
        1,
        "openai:gpt",
        state,
    )
    assert row.tokens == 100
    assert row.planned_size == "S"
    assert row.working_seconds == 1_800
    assert row.pull_request == 11


def test_an_open_or_missing_pull_request_gives_no_row(github: FakeGitHub) -> None:
    github.pull_request_states[11] = "open"

    for log in (_log(11), _log(None)):
        assert finished_rows(cast(GitHub, github), ISSUE, cast(Log, log), None) == []

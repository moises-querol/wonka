from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from fake_github import FakeGitHub

from wonka.estimate.history import gather, model_tokens, working_time
from wonka.git import GitError, GitHub, IssueReference
from wonka.store import HistoryRow
from wonka.store.sqlite import SQLiteStore
from wonka.workspace.log import Log

SLUG = "acme/widgets"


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


@pytest.fixture
def store(tmp_path: Path) -> SQLiteStore:
    return SQLiteStore(tmp_path / "wonka.db")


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


def test_gather_adds_rows_only_for_finished_issues_without_one(
    store: SQLiteStore, github: FakeGitHub
) -> None:
    for number, pull_request in ((1, 11), (2, 12), (3, None), (4, 14)):
        store.save_log(IssueReference("acme", "widgets", number), _log(pull_request))
    store.save_log(IssueReference("acme", "gadgets", 1), _log(21))
    github.pull_request_states.update(
        {11: "merged", 12: "open", 14: "closed", 21: "merged"}
    )
    kept = HistoryRow(SLUG, 4, "openai:gpt", 5, "closed")
    store.add_history([kept])

    assert gather(cast(GitHub, github), store, SLUG) == 1
    assert gather(cast(GitHub, github), store, SLUG) == 0

    rows = store.history("acme")
    assert [(row.slug, row.number) for row in rows] == [(SLUG, 1), (SLUG, 4)]
    assert rows[0].tokens == 100
    assert rows[0].planned_size == "S"
    assert rows[0].working_seconds == 1_800
    assert rows[1] == kept


def test_an_unreadable_pull_request_is_printed_and_the_others_are_gathered(
    store: SQLiteStore, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    store.save_log(IssueReference("acme", "widgets", 1), _log(11))
    store.save_log(IssueReference("acme", "widgets", 2), _log(12))
    github.state_errors[11] = GitError("HTTP 502")
    github.pull_request_states[12] = "merged"

    assert gather(cast(GitHub, github), store, SLUG) == 1

    assert "acme/widgets#1: could not read its history: HTTP 502" in (
        capsys.readouterr().err
    )

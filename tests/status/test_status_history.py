from __future__ import annotations

import json
from dataclasses import replace

import pytest
from helpers import configure

from wonka import cli
from wonka.settings import workspace_store
from wonka.store import HistoryRow

MERGED = HistoryRow(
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


def _history(capsys: pytest.CaptureFixture[str], repository: str) -> object:
    assert cli.main(["status", "--history", repository]) == 0
    return json.loads(capsys.readouterr().out)


def test_history_lists_each_finished_issue_once_with_its_figures(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[serve]\nworkers = 3\n")
    # No issue has a log: the history outlives the logs `clean` deletes.
    workspace_store().add_history(
        [
            MERGED,
            replace(MERGED, model="openai:gpt", tokens=500),
            HistoryRow("acme/widgets", 3, "openai:gpt", 10, "closed"),
            HistoryRow("acme/gadgets", 1, "openai:gpt", 99, "merged"),
        ]
    )

    assert _history(capsys, "acme/widgets") == {
        "repository": "acme/widgets",
        "workers": 3,
        "issues": [
            {
                "number": 3,
                "outcome": "closed",
                "size": None,
                "measured_size": None,
                "kind": [],
                "tokens": {"total": 10, "by_model": {"openai:gpt": 10}},
                "seconds": {"working": 0, "elapsed": None},
                "runs": 0,
                "review_rounds": 0,
                "pull_request": None,
                "issue_opened_at": None,
                "started_at": None,
                "pull_request_opened_at": None,
                "ended_at": None,
            },
            {
                "number": 7,
                "outcome": "merged",
                "size": "M",
                "measured_size": "L",
                "kind": ["node", "python"],
                "tokens": {
                    "total": 3_000_500,
                    "by_model": {"anthropic:claude": 3_000_000, "openai:gpt": 500},
                },
                "seconds": {"working": 1_200, "elapsed": 24 * 3600},
                "runs": 2,
                "review_rounds": 1,
                "pull_request": 12,
                "issue_opened_at": "2026-01-01T00:00:00+00:00",
                "started_at": "2026-01-02T00:00:00+00:00",
                "pull_request_opened_at": "2026-01-02T00:20:00+00:00",
                "ended_at": "2026-01-03T00:00:00+00:00",
            },
        ],
    }


@pytest.mark.parametrize(
    "repository", ["acme/widgets", "https://github.com/acme/widgets"]
)
def test_history_of_a_repository_without_one_is_empty_and_creates_no_store(
    repository: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _history(capsys, repository) == {
        "repository": "acme/widgets",
        "workers": 2,
        "issues": [],
    }
    assert not workspace_store().exists()


def test_history_names_a_repository_that_is_not_owner_and_name(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit):
        cli.main(["status", "--history", "widgets"])

    assert "widgets" in capsys.readouterr().err

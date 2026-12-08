"""Retention writes a finished issue's history rows before it forgets its records."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from fake_github import FakeGitHub
from helpers import StoredPlan, configure, issue_at, read_log, write_log

from wonka import cli
from wonka.clean import retention
from wonka.git import Comment, GitError, GitHub, PullRequestFile
from wonka.store import HistoryRow
from wonka.store.sqlite import SQLiteStore
from wonka.workspace.log import LOG_VERSION

USAGE = {"claude": {"input_tokens": 900, "output_tokens": 100}}


def _finished_issue(tmp_path: Path, status: str = "pr_open") -> Path:
    folder = tmp_path / "workspace" / "acme" / "widgets" / "42"
    (folder / "repo").mkdir(parents=True)
    StoredPlan(folder).write_text("## Category\nfeat, M\n")
    write_log(
        folder,
        {
            "version": LOG_VERSION,
            "repository": "acme/widgets",
            "status": status,
            "pull_request": {"number": 7, "url": "https://example/pr"},
            "measured": {"commit": "abc", "size": "L"},
            "settings": {
                "file": None,
                "values": {},
                "toolchains": [
                    {
                        "folder": ".",
                        "toolchain": "python",
                        "image": "uv",
                        "source": "default",
                    }
                ],
            },
            "planning": [
                {
                    "model": "anthropic:opus",
                    "usage": {"opus": {"input_tokens": 50, "output_tokens": 50}},
                    "tool_calls": [],
                    "started_at": "2026-01-01T10:00:00+00:00",
                    "finished_at": "2026-01-01T10:05:00+00:00",
                }
            ],
            "runs": [
                {
                    "run": 1,
                    "trigger": "label",
                    "started_at": "2026-01-01T10:10:00+00:00",
                    "finished_at": "2026-01-01T10:25:00+00:00",
                    "outcome": "published",
                    "rounds": [
                        {"round": 1, "model": "anthropic:claude", "usage": USAGE}
                    ],
                    "model_calls": [],
                }
            ],
        },
    )
    return folder


def _row(model: str, tokens: int) -> HistoryRow:
    return HistoryRow(
        slug="acme/widgets",
        number=42,
        model=model,
        tokens=tokens,
        outcome="merged",
        planned_size="M",
        measured_size="L",
        toolchains=("python",),
        runs=1,
        working_seconds=1_200,
        review_rounds=1,
        pull_request=7,
        issue_opened_at="2025-12-31T09:00:00Z",
        started_at="2026-01-01T10:00:00+00:00",
        pull_request_opened_at="2026-01-01T00:00:00Z",
        ended_at="2026-01-02T00:00:00Z",
    )


def _merged(github: FakeGitHub) -> None:
    github.pull_request_states[7] = "merged"
    github.diagnostic_issue = replace(
        github.diagnostic_issue, created_at="2025-12-31T09:00:00Z"
    )
    github.review_summaries = [
        Comment(1, "review", "octocat", "MEMBER", "Fix", "", state="CHANGES_REQUESTED"),
        Comment(2, "review", "octocat", "MEMBER", "", "", state="APPROVED"),
    ]


ROWS = [_row("anthropic:claude", 1_000), _row("anthropic:opus", 100)]


def test_a_merge_keeps_one_row_per_model_after_the_purge(
    tmp_path: Path, github: FakeGitHub
) -> None:
    folder = _finished_issue(tmp_path)
    _merged(github)
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 2, 0),)

    assert cli.main(["clean", "--purge"]) == 0

    assert read_log(folder) is None
    store = SQLiteStore(tmp_path / "workspace" / "wonka.db")
    assert store.history("acme") == ROWS


def test_an_issue_its_step_finished_keeps_its_history_under_zero_retention(
    tmp_path: Path, github: FakeGitHub
) -> None:
    configure("[retention]\nrecord_days = 0\n")
    folder = _finished_issue(tmp_path, "merged")
    _merged(github)

    retention.finish(issue_at(folder), cast(GitHub, github))

    assert read_log(folder) is None
    assert _store(tmp_path).history("acme") == ROWS


def test_clean_keeps_the_history_of_an_issue_already_finished(
    tmp_path: Path, github: FakeGitHub
) -> None:
    configure("[retention]\nrecord_days = 0\n")
    folder = _finished_issue(tmp_path, "merged")
    _merged(github)

    assert cli.main(["clean"]) == 0

    assert read_log(folder) is None
    assert _store(tmp_path).history("acme") == ROWS


def _store(tmp_path: Path) -> SQLiteStore:
    return SQLiteStore(tmp_path / "workspace" / "wonka.db")


def test_a_history_that_cannot_be_read_is_logged_and_the_records_still_go(
    tmp_path: Path,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = _finished_issue(tmp_path)
    github.pull_request_states[7] = "closed"

    def fail(*_: object) -> object:
        raise GitError("HTTP 502")

    monkeypatch.setattr(github, "reviews", fail)

    assert cli.main(["clean", "--purge"]) == 0

    assert read_log(folder) is None
    assert not folder.exists()
    output = capsys.readouterr().out
    assert "retention: could not record the history" in output
    assert "HTTP 502" in output
    assert _store(tmp_path).history("acme") == []

"""Each `work` pass records the endings of pull requests that left the open list."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest
from fake_github import FakeGitHub
from helpers import (
    FakeAgentRuns,
    StoredPlan,
    messages,
    publish_first,
    read_log,
    stored_history,
    write_log,
)

from wonka import cli
from wonka.git import (
    GitHub,
    IssueReference,
    PullRequest,
    PullRequestFile,
    UnavailableError,
)
from wonka.settings import workspace_store
from wonka.store import IssueHeldError
from wonka.store.sqlite import SQLiteStore
from wonka.work import command as work_command
from wonka.workspace.log import LOG_VERSION

ISSUE = IssueReference("acme", "widgets", 42)
URL = "https://github.com/acme/widgets/pull/7"
UPDATED = "2026-01-01T12:00:00+00:00"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    """Issue 42, no longer labelled, with its pull request 7 recorded open."""
    folder = tmp_path / "workspace" / "acme" / "widgets" / "42"
    (folder / "repo").mkdir(parents=True)
    write_log(
        folder,
        {
            "version": LOG_VERSION,
            "repository": "acme/widgets",
            "status": "pr_open",
            "updated_at": UPDATED,
            "pull_request": {"number": 7, "url": URL},
            "planning": [
                {"model": "anthropic:opus", "usage": {"opus": {"input_tokens": 9}}}
            ],
        },
    )
    return folder


def test_a_pass_records_a_merge_that_left_the_open_list(
    folder: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    github.pull_request_states[7] = "merged"
    github.pull_request_file_list = (PullRequestFile("a.py", "added", 1, 0),)

    assert cli.main(["work", "acme/widgets"]) == 0

    log = read_log(folder)
    assert log["status"] == "merged"
    assert log["updated_at"] == UPDATED
    assert log["issue_closed"] is True
    history = stored_history(workspace_store(), "acme")
    assert [(row.number, row.outcome, row.tokens) for row in history] == [
        (42, "merged", 9)
    ]
    assert messages(capsys.readouterr().out) == [
        "acme/widgets#42 Closed the issue, which the merge left open: "
        "https://github.com/acme/widgets/issues/42",
        f"acme/widgets#42 Pull request merged: {URL}",
        "acme/widgets No open issues labelled 'wonka' in acme/widgets.",
    ]


def test_a_pull_request_still_open_costs_no_call(
    folder: Path, github: FakeGitHub
) -> None:
    github.open_pull_requests = [PullRequest(7, URL, branch="wonka/42-x")]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.state_lookups == []
    assert read_log(folder)["status"] == "pr_open"


def test_an_issue_a_step_holds_is_left_to_the_next_pass(
    folder: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    github.pull_request_states[7] = "closed"

    def held(self: SQLiteStore, issue: IssueReference) -> object:
        raise IssueHeldError(f"{issue.url} is held")

    monkeypatch.setattr(SQLiteStore, "hold", held)

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.state_lookups == []
    assert read_log(folder)["status"] == "pr_open"


def test_a_repository_that_cannot_be_listed_fails_the_pass(
    folder: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    github.read_failures["pull_requests"] = OSError("HTTP 502")

    assert cli.main(["work", "acme/widgets"]) == 1

    assert "ERROR acme/widgets HTTP 502" in capsys.readouterr().err
    assert github.state_lookups == []


def test_an_outage_while_listing_pull_requests_stops_the_pass(
    folder: Path, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    github.read_failures["pull_requests"] = UnavailableError("HTTP 503")

    assert cli.main(["work", "acme/widgets"]) == 1

    assert github.listed == []
    errors = capsys.readouterr().err
    assert "Stopped this pass, and the next one tries again: HTTP 503" in errors
    assert errors.count("HTTP 503") == 1


def test_the_step_a_closed_pull_request_delivery_queues_records_its_ending(
    labelled: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    cli.main(["plan", ISSUE.url])
    publish_first(labelled, agent_runs)
    spent = read_log(labelled)
    spent["planning"] = [
        {"model": "anthropic:opus", "usage": {"opus": {"input_tokens": 9}}}
    ]
    write_log(labelled, spent)
    github.pull_request_states[7] = "merged"
    github.pull_request_file_list = (PullRequestFile("a.py", "added", 1, 0),)

    assert work_command.step(cast(GitHub, github), ISSUE) is False

    assert read_log(labelled)["status"] == "merged"
    history = stored_history(workspace_store(), "acme")
    assert [(row.number, row.outcome) for row in history] == [(42, "merged")]

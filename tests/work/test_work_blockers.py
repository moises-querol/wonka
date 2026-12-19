from __future__ import annotations

import pytest
from fake_github import FakeGitHub
from helpers import PLAN, FakeAgentRuns, StoredPlan, read_log, stamped, verdict, writes

from wonka import cli
from wonka.git import (
    GitError,
    IssueReference,
    LabelledIssue,
)

ISSUE = IssueReference("acme", "widgets", 42)


def test_work_skips_an_issue_with_an_open_blocker(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocker = IssueReference("acme", "widgets", 41)
    github.labelled = [LabelledIssue(ISSUE, 1)]
    github.blocking_issues[ISSUE.number] = [blocker]

    assert cli.main(["work", "acme/widgets"]) == 0

    output = capsys.readouterr().out
    assert "blocked" in output
    assert "#41" in output
    assert agent_runs.created == []
    assert not labelled.exists()
    assert github.created == []
    assert github.replies == []
    assert github.checked_commits == []
    assert github.blocking_lookups == [ISSUE]


def test_work_proceeds_when_all_blockers_are_closed(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.labelled = [LabelledIssue(ISSUE, 2)]
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.blocking_lookups == [ISSUE]
    assert "blocked" not in capsys.readouterr().out
    assert read_log(labelled)["status"] == "pr_open"


def test_work_prints_a_cross_repository_blocker_url(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocker = IssueReference("other", "gadgets", 8)
    github.labelled = [LabelledIssue(ISSUE, 1)]
    github.blocking_issues[ISSUE.number] = [blocker]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert f"Issue is blocked by: {blocker.url}" in capsys.readouterr().out
    assert agent_runs.created == []


def test_work_continues_after_a_blocker_read_failure(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocked = IssueReference("acme", "widgets", 41)
    github.labelled = [LabelledIssue(blocked, 1), LabelledIssue(ISSUE)]
    github.blocking_error = GitError("Could not read blockers")
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 1

    output = capsys.readouterr()
    assert "Could not read blockers" in output.err
    assert read_log(labelled)["status"] == "pr_open"
    assert github.blocking_lookups == [blocked]


def test_work_debug_logs_open_blockers_including_an_empty_result(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    blocked = IssueReference("acme", "widgets", 41)
    blocker = IssueReference("acme", "widgets", 40)
    github.labelled = [LabelledIssue(blocked, 1), LabelledIssue(ISSUE, 1)]
    github.blocking_issues[blocked.number] = [blocker]
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets", "--debug"]) == 0

    logged = stamped(capsys.readouterr().out)
    assert (
        f"DEBUG acme/widgets#41 issue #41: open blockers: ['{blocker.url}']" in logged
    )
    assert "DEBUG acme/widgets#42 issue #42: open blockers: []" in logged

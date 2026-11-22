from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import (
    BRANCH,
    ISSUE_URL,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    git,
    printed,
    publish_first,
    read_log,
    verdict,
    writes,
)

from wonka import cli
from wonka.apply import command as apply_command
from wonka.git import Check, Comment, GitError, PullRequestFile


def test_a_merged_pull_request_is_a_successful_terminal_outcome(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    agent_runs.model.calls.clear()
    github.pull_request_states[7] = "merged"
    github.pull_request_file_list = (
        PullRequestFile("src/wonka/work/feature.py", "added", 40, 0),
    )
    monkeypatch.setattr(
        apply_command,
        "_prepare_repository",
        lambda *args: pytest.fail("a merged pull request must not open a clone"),
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert printed(capsys.readouterr().out) == [
        f"Closed the issue, which the merge left open: {ISSUE_URL}",
        f"Pull request merged: {PULL_REQUEST_URL}. Nothing more to do.",
    ]
    assert github.closed_issue_numbers == [42]
    log = read_log(plan)
    assert log["status"] == "merged"
    assert log["issue_closed"] is True
    assert log["merged"] == {
        "changed": ["src/wonka/work/feature.py"],
        "added": ["src/wonka/work/feature.py"],
        "modules": ["src/wonka/work/"],
        "documentation": False,
        "additions": 40,
        "deletions": 0,
    }
    assert github.state_lookups == [("acme/widgets", 7)]
    assert github.file_lookups == [("acme/widgets", 7)]
    assert agent_runs.requests == []
    assert agent_runs.model.calls == []
    assert github.checked_commits == []
    assert len(github.created) == 1
    assert github.replies == []
    assert git(plan.parent / "repo", "status", "--porcelain") == ""


def test_a_recorded_merged_pull_request_needs_no_github_activity(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    log_file = plan.parent / "log.json"
    log = json.loads(log_file.read_text(encoding="utf-8"))
    log["status"] = "merged"
    log["issue_closed"] = True
    log_file.write_text(json.dumps(log), encoding="utf-8")
    agent_runs.model.calls.clear()
    monkeypatch.setattr(
        apply_command,
        "_prepare_repository",
        lambda *args: pytest.fail("a merged pull request must not open a clone"),
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert printed(capsys.readouterr().out) == [
        f"Pull request merged: {PULL_REQUEST_URL}. Nothing more to do."
    ]
    assert github.closed_issue_numbers == []
    assert github.state_lookups == []
    assert github.file_lookups == []
    assert github.checked_commits == []
    assert len(github.created) == 1
    assert github.replies == []
    assert agent_runs.requests == []
    assert agent_runs.model.calls == []


def _merged_and_recorded(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publish, then record the pull request as merged, as Wonka's own merge does."""
    publish_first(plan, agent_runs)
    log_file = plan.parent / "log.json"
    log = json.loads(log_file.read_text(encoding="utf-8"))
    log["status"] = "merged"
    log_file.write_text(json.dumps(log), encoding="utf-8")
    monkeypatch.setattr(
        apply_command,
        "_prepare_repository",
        lambda *args: pytest.fail("a merged pull request must not open a clone"),
    )


def test_an_issue_github_closed_after_the_merge_is_left_alone(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _merged_and_recorded(plan, agent_runs, monkeypatch)
    github.diagnostic_issue = replace(github.diagnostic_issue, open=False)
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert printed(capsys.readouterr().out) == [
        f"Pull request merged: {PULL_REQUEST_URL}. Nothing more to do."
    ]
    assert github.closed_issue_numbers == []
    assert read_log(plan)["issue_closed"] is True


def test_an_issue_reopened_after_wonka_closed_it_stays_open(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _merged_and_recorded(plan, agent_runs, monkeypatch)

    assert cli.main(["apply", str(plan)]) == 0
    assert cli.main(["apply", str(plan)]) == 0

    assert github.closed_issue_numbers == [42]


def test_a_failed_issue_read_after_a_merge_is_printed_and_retried(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _merged_and_recorded(plan, agent_runs, monkeypatch)
    github.read_failures["issue"] = GitError("gh failed: HTTP 502")
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert "Could not close the issue" in capsys.readouterr().err
    assert "issue_closed" not in read_log(plan)

    del github.read_failures["issue"]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.closed_issue_numbers == [42]


def test_a_failed_files_read_of_a_merge_is_printed_and_retried_by_a_later_apply(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    github.pull_request_states[7] = "merged"
    github.file_error = GitError("gh failed: HTTP 403")
    monkeypatch.setattr(
        apply_command,
        "_prepare_repository",
        lambda *args: pytest.fail("a merged pull request must not open a clone"),
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert "could not read the merged pull request's files" in capsys.readouterr().err
    log = read_log(plan)
    assert log["status"] == "pr_open"
    assert "merged" not in log

    github.file_error = None
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 2, 0),)

    assert cli.main(["apply", str(plan)]) == 0

    log = read_log(plan)
    assert log["status"] == "merged"
    assert log["merged"]["changed"] == ["feature.py"]
    assert github.file_lookups == [("acme/widgets", 7)] * 2


def test_a_closed_pull_request_stops_without_examining_new_work(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    head = git(origin, "rev-parse", BRANCH)
    plan.write_text("# Generated plan\n\nAn edited plan.\n", encoding="utf-8")
    github.comments = [
        Comment(3, "conversation", "maintainer", "OWNER", "Rename it.", "new")
    ]
    github.pull_request_states[7] = "closed"
    agent_runs.model.calls.clear()
    monkeypatch.setattr(
        apply_command,
        "_prepare_repository",
        lambda *args: pytest.fail("a closed pull request must not open a clone"),
    )
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    (line,) = printed(capsys.readouterr().out)
    assert PULL_REQUEST_URL in line
    assert "closed without merging" in line
    assert "Reopen it on GitHub to continue" in line
    assert "delete the issue's folder and branch to start over" in line
    assert read_log(plan)["status"] == "closed"
    assert github.state_lookups == [("acme/widgets", 7)]
    assert agent_runs.requests == []
    assert agent_runs.model.calls == []
    assert github.checked_commits == []
    assert len(github.created) == 1
    assert github.replies == []
    assert git(origin, "rev-parse", BRANCH) == head

    assert cli.main(["apply", str(plan)]) == 0

    assert github.state_lookups == [("acme/widgets", 7)] * 2


@pytest.mark.parametrize("cleaned", [False, True])
@pytest.mark.parametrize("trigger", ["pr_comments", "ci_failures", "plan_updated"])
def test_a_reopened_pull_request_resumes_on_the_same_branch(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
    cleaned: bool,
    trigger: str,
) -> None:
    publish_first(plan, agent_runs)
    head = git(origin, "rev-parse", BRANCH)
    github.pull_request_states[7] = "closed"
    assert cli.main(["apply", str(plan)]) == 0
    if cleaned:
        assert cli.main(["clean"]) == 0
        assert not (plan.parent / "repo").exists()
    github.pull_request_states[7] = "open"
    github.checks_ran_on(head)
    if trigger == "pr_comments":
        github.comments = [
            Comment(3, "conversation", "maintainer", "OWNER", "Rename it.", "new")
        ]
        name = "renamed.py"
    elif trigger == "ci_failures":
        github.check_runs = [Check(1, "tests", "completed", "failure")]
        name = "fixed.py"
    else:
        plan.write_text("# Generated plan\n\nAn edited plan.\n", encoding="utf-8")
        name = "docs.md"
    agent_runs.script = [writes(name), verdict(), lambda tools: "Clean."]
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert (plan.parent / "repo").is_dir()
    assert read_log(plan)["runs"][-1]["trigger"] == trigger
    assert len(github.created) == 1
    assert git(origin, "show", f"{BRANCH}:{name}")
    assert capsys.readouterr().out.splitlines()[-1] == PULL_REQUEST_URL


def test_an_issue_without_a_pull_request_makes_no_state_lookup(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.state_lookups == []
    assert read_log(plan)["status"] == "pr_open"

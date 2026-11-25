from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import (
    BRANCH,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    configure,
    git,
    publish_first,
    read_log,
    subjects,
    verdict,
    writes,
)

from wonka import cli
from wonka.apply.ci_review import MAX_LOGGED_CHECKS, checks_text
from wonka.git import Check, Comment, GitError

LINT = Check(1, "lint", "completed", "failure", actions=True)
TESTS = Check(2, "tests", "completed", "success", actions=True)
STATUS_URL = "https://ci.example.com/statuses/9"
FAILED_STATUS = Check(
    9,
    "ci/external",
    "completed",
    "failure",
    summary="Build failed",
    html_url=STATUS_URL,
)


@pytest.fixture
def published(plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub) -> Path:
    """A plan whose pull request is open, with checks on the commit Wonka pushed."""
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    return plan


def test_failed_checks_of_the_pull_request_are_fixed_and_pushed(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    pushed = read_log(published)["head_commit"]
    github.check_runs = [LINT, TESTS]
    github.logs = {1: "feature.py:1:1: E501 line too long"}
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]

    assert cli.main(["apply", str(published)]) == 0

    request = agent_runs.requests[0]
    assert request.startswith("The plan is implemented and its pull request is open")
    assert (
        '<ci_check name="lint" conclusion="failure">\n'
        "End of its log:\nfeature.py:1:1: E501"
    ) in request
    assert "`tests`" not in request
    assert github.checked_commits == [pushed]
    assert subjects(origin)[0] == "fix: make CI pass (#42)"
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 2"
    assert github.replies == []
    assert len(agent_runs.created) == 2
    log = read_log(published)
    run = log["runs"][1]
    assert (run["trigger"], run["outcome"]) == ("ci_failures", "published")
    assert run["ci_failures"] == ["lint"]
    assert run["rounds"][0]["input"] == "ci_failures"
    assert "refactor" not in run
    assert log["ci_reviewed_commit"] == pushed
    assert log["head_commit"] != pushed


def test_checks_that_are_still_running_start_no_run(
    published: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.check_runs = [Check(1, "lint", "in_progress", None), TESTS]
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "1 CI check(s) are still running: lint",
        f"Nothing to do. Pull request: {PULL_REQUEST_URL}",
    ]
    assert agent_runs.requests == []


def test_a_queued_dependabot_check_holds_nothing_by_default(
    published: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.check_runs = [Check(1, ".github/dependabot.yml", "queued", None), TESTS]
    agent_runs.forget()
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert "still running" not in capsys.readouterr().out
    assert agent_runs.requests == []
    assert github.drafts == [False]


def test_failed_checks_of_a_head_someone_else_pushed_are_fixed(
    published: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    tmp_path: Path,
    push_to_origin: Callable[..., None],
) -> None:
    push_to_origin("upstream.py", "UPSTREAM = 1\n")
    other = tmp_path / "other"
    git(other, "switch", BRANCH)
    git(other, "merge", "--no-edit", "origin/main")
    git(other, "push", "origin", BRANCH)
    merged = git(origin, "rev-parse", BRANCH)
    github.checks_ran_on(merged)
    github.check_runs = [LINT]
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]

    assert cli.main(["apply", str(published)]) == 0

    assert github.checked_commits == [merged]
    assert "ci_check" in agent_runs.requests[0]
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 2"
    assert git(origin, "show", f"{BRANCH}:upstream.py") == "UPSTREAM = 1"
    log = read_log(published)
    assert log["runs"][-1]["trigger"] == "ci_failures"
    assert log["ci_reviewed_commit"] == merged


def test_a_failure_that_could_not_be_fixed_is_not_taken_up_again(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    github.check_runs = [LINT]
    agent_runs.script = [lambda tools: "The workflow itself is broken.", verdict()]

    assert cli.main(["apply", str(published)]) == 0
    agent_runs.forget()
    assert cli.main(["apply", str(published)]) == 0

    assert agent_runs.requests == []
    assert subjects(origin) == ["feat: add the feature (#42)"]
    assert len(read_log(published)["runs"]) == 2


def test_checks_the_token_may_not_read_are_skipped_and_said_so(
    published: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.checks_error = GitError("gh failed: HTTP 403: Resource not accessible")

    assert cli.main(["apply", str(published)]) == 0

    assert agent_runs.requests == []
    assert (
        "Could not read the pull request's CI checks: gh failed: HTTP 403: "
        "Resource not accessible." in capsys.readouterr().err
    )


def test_review_comments_and_failed_checks_are_handled_in_one_run(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    github.check_runs = [LINT]
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename.", "t")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["apply", str(published)]) == 0

    request = agent_runs.requests[0]
    assert '<comment author="maintainer">\nRename.\n</comment>' in request
    assert "CI checks that fail on the pull request, to fix as well:" in request
    assert read_log(published)["runs"][1]["trigger"] == "pr_comments"
    assert subjects(origin)[0] == "fix: address review comments (#42)"
    assert len(github.replies) == 1


def test_logs_are_read_for_a_limited_number_of_failed_actions_jobs(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    jobs = [
        Check(number, f"job-{number}", "completed", "failure", actions=True)
        for number in range(MAX_LOGGED_CHECKS + 1)
    ]
    external = Check(99, "external", "completed", "timed_out", summary="Too slow")
    github.check_runs = [external, *jobs]
    github.logs = {check.id: f"log of {check.name}" for check in [external, *jobs]}
    agent_runs.script = [lambda tools: "Nothing to fix here.", verdict()]

    assert cli.main(["apply", str(published)]) == 0

    request = agent_runs.requests[0]
    assert '<ci_check name="external" conclusion="timed_out">\nToo slow' in request
    assert "log of external" not in request
    assert f"log of job-{MAX_LOGGED_CHECKS - 2}" in request
    assert f"log of job-{MAX_LOGGED_CHECKS - 1}" not in request
    assert f'<ci_check name="job-{MAX_LOGGED_CHECKS}" conclusion="failure">' in request


def test_checks_text_says_when_github_reports_nothing() -> None:
    text = checks_text([Check(1, "lint", "completed", "failure")])

    assert text == (
        '<ci_check name="lint" conclusion="failure">\n'
        "GitHub reports no output for it.\n"
        "</ci_check>"
    )


def test_a_failed_commit_status_starts_a_repair_round_without_its_log(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    pushed = read_log(published)["head_commit"]
    github.check_statuses = [FAILED_STATUS]
    agent_runs.script = [
        lambda tools: "The status comes from another service.",
        verdict(),
    ]

    assert cli.main(["apply", str(published)]) == 0

    request = agent_runs.requests[0]
    assert (
        '<ci_check name="ci/external" conclusion="failure">\n'
        f"Build failed\n{STATUS_URL}\n"
        "</ci_check>"
    ) in request
    assert github.requested_logs == []
    assert github.checked_commits == [pushed]
    assert read_log(published)["runs"][1]["ci_failures"] == ["ci/external"]


def test_a_failed_status_context_named_in_skip_checks_counts_as_green(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nskip_checks = ["ci/*"]\n')
    github.check_statuses = [FAILED_STATUS]
    agent_runs.forget()

    assert cli.main(["apply", str(published)]) == 0

    assert agent_runs.requests == []
    assert github.requested_logs == []
    assert github.drafts == [False]


def test_checks_named_in_the_skip_setting_are_ignored(
    published: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    configure('[github]\nskip_checks = ["lint", "deploy-*"]\n')
    github.check_runs = [
        LINT,
        TESTS,
        Check(5, "deploy-preview", "in_progress", None),
        Check(6, "deploy-docs", "completed", "failure"),
    ]
    agent_runs.forget()

    assert cli.main(["apply", str(published)]) == 0

    assert agent_runs.requests == []
    assert github.drafts == [False]
    assert len(read_log(published)["runs"]) == 1


def test_a_commit_whose_only_checks_are_skipped_counts_as_green(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
) -> None:
    configure('[github]\nskip_checks = ["lint", "tests"]\n')
    push_to_origin(".github/workflows/ci.yml", "on: push\n")
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    github.check_runs = [LINT, TESTS]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.drafts == [False]


READ_CHECK_STATUS = Check(
    20, "wonka/read-check", "in_progress", None, summary="Waits for a reviewer"
)


def test_wonkas_pending_read_check_status_counts_for_nothing(
    published: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.check_runs = [TESTS]
    github.check_statuses = [READ_CHECK_STATUS]
    agent_runs.forget()

    assert cli.main(["apply", str(published)]) == 0

    assert agent_runs.requests == []
    assert github.drafts == [False]


def test_a_head_with_only_wonkas_status_is_judged_as_one_without_checks(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
) -> None:
    push_to_origin(".github/workflows/ci.yml", "on: push\n")
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    github.check_statuses = [
        replace(READ_CHECK_STATUS, status="completed", conclusion="success")
    ]

    assert cli.main(["apply", str(plan)]) == 0

    # Its CI has not started, so the pull request is not green yet.
    assert github.drafts == []

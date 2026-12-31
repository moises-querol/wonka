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
    StoredPlan,
    configure,
    git,
    publish_first,
    read_log,
    subjects,
    verdict,
    write_log,
    writes,
)

from wonka import cli
from wonka.apply.ci_review import MAX_LOGGED_CHECKS, checks_text
from wonka.git import Check, Comment, GitError

LINT = Check(1, "lint", "completed", "failure", has_log=True)
TESTS = Check(2, "tests", "completed", "success", has_log=True)
BILLING = "The job was not started because recent account payments have failed."
STATUS_URL = "https://ci.example.com/statuses/9"
FAILED_STATUS = Check(
    9,
    "ci/external",
    "completed",
    "failure",
    summary="Build failed",
    details_url=STATUS_URL,
)


@pytest.fixture
def published(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> StoredPlan:
    """A plan whose pull request is open, with checks on the commit Wonka pushed."""
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    return plan


def test_failed_checks_of_the_pull_request_are_fixed_and_pushed(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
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
    published: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.check_runs = [Check(1, "lint", "in_progress", None), TESTS]
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert capsys.readouterr().out.splitlines() == [
        f"Waiting for 1 CI check(s): lint. Pull request: {PULL_REQUEST_URL}",
    ]
    assert agent_runs.requests == []


def test_a_queued_dependabot_check_holds_nothing_by_default(
    published: StoredPlan,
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
    published: StoredPlan,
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
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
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
    published: StoredPlan,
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
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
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
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    jobs = [
        Check(number, f"job-{number}", "completed", "failure", has_log=True)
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


def test_checks_text_says_when_the_forge_reports_nothing() -> None:
    text = checks_text([Check(1, "lint", "completed", "failure")])

    assert text == (
        '<ci_check name="lint" conclusion="failure">\n'
        "The forge reports no output for it.\n"
        "</ci_check>"
    )


def test_a_failed_commit_status_starts_a_repair_round_without_its_log(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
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
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nskip_checks = ["ci/*"]\n')
    github.check_statuses = [FAILED_STATUS]
    agent_runs.forget()

    assert cli.main(["apply", str(published)]) == 0

    assert agent_runs.requests == []
    assert github.requested_logs == []
    assert github.drafts == [False]


def test_checks_named_in_the_skip_setting_are_ignored(
    published: StoredPlan,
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
    plan: StoredPlan,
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


def test_a_job_that_never_started_waits_for_a_person_and_starts_no_run(
    published: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    unexplained = Check(3, "build", "completed", "failure", has_log=True)
    github.check_runs = [LINT, TESTS, unexplained]
    github.never_started = {LINT.id: BILLING, unexplained.id: ""}
    agent_runs.forget()
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "Waiting for a person: GitHub never started 2 CI job(s), which no change "
        "to the code can fix. Re-run them once the cause is gone. "
        f"Pull request: {PULL_REQUEST_URL}",
        f"- lint: {BILLING}",
        "- build: GitHub gives no reason.",
    ]
    assert agent_runs.requests == []
    assert github.requested_logs == []
    assert github.drafts == []
    assert github.merges == []
    log = read_log(published)
    assert len(log["runs"]) == 1
    assert "ci_reviewed_commit" not in log


def test_a_ready_pull_request_with_a_job_that_never_started_is_not_merged(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure('[github]\nauto_merge = "yolo"\n')
    assert github.pull_request is not None
    github.pull_request = replace(github.pull_request, draft=False)
    log = read_log(published)
    log["draft_state"] = "ready"
    write_log(published, log)
    github.check_runs = [LINT, TESTS]
    github.never_started = {LINT.id: BILLING}
    agent_runs.forget()

    assert cli.main(["apply", str(published)]) == 0

    assert github.merges == []
    assert agent_runs.requests == []


def test_a_job_that_never_started_is_named_beside_checks_still_running(
    published: StoredPlan, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    github.check_runs = [LINT, Check(2, "tests", "in_progress", None)]
    github.never_started = {LINT.id: BILLING}
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    out = capsys.readouterr().out
    assert f"- lint: {BILLING}" in out
    assert "Waiting for 1 CI check(s): tests." in out


@pytest.mark.parametrize(("conclusion", "runs"), [("failure", 2), ("success", 1)])
def test_a_job_re_run_on_the_same_commit_is_judged_as_usual(
    published: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    conclusion: str,
    runs: int,
) -> None:
    github.check_runs = [LINT, TESTS]
    github.never_started = {LINT.id: BILLING}
    assert cli.main(["apply", str(published)]) == 0
    assert github.drafts == []

    # A re-run is a new job, with an id of its own.
    github.check_runs = [replace(LINT, id=11, conclusion=conclusion), TESTS]
    agent_runs.forget()
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]
    assert cli.main(["apply", str(published)]) == 0

    assert len(read_log(published)["runs"]) == runs
    assert github.drafts == ([False] if conclusion == "success" else [])


def test_only_the_checks_that_ran_are_worked_on_beside_blocked_ones(
    published: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    build = Check(3, "build", "completed", "failure", has_log=True)
    github.check_runs = [LINT, build]
    github.never_started = {LINT.id: BILLING}
    agent_runs.script = [lambda tools: "Nothing to fix here.", verdict()]

    assert cli.main(["apply", str(published)]) == 0

    request = agent_runs.requests[0]
    assert '<ci_check name="build"' in request
    assert '<ci_check name="lint"' not in request
    run = read_log(published)["runs"][1]
    assert (run["ci_failures"], run["ci_blocked"]) == (["build"], ["lint"])

    # Neither is worked on again while the block lasts.
    agent_runs.forget()
    capsys.readouterr()
    assert cli.main(["apply", str(published)]) == 0
    assert agent_runs.requests == []
    out = capsys.readouterr().out
    assert f"- lint: {BILLING}" in out
    assert "1 CI check(s) still fail after Wonka worked on them: build." in out

    # The blocked job then runs on the same commit and fails: only it is new.
    github.check_runs = [replace(LINT, id=11), build]
    agent_runs.script = [lambda tools: "Nothing to fix here.", verdict()]
    assert cli.main(["apply", str(published)]) == 0
    assert '<ci_check name="lint"' in agent_runs.requests[0]
    assert '<ci_check name="build"' not in agent_runs.requests[0]

    agent_runs.forget()
    assert cli.main(["apply", str(published)]) == 0
    assert agent_runs.requests == []


def test_a_blocked_job_that_shares_a_failed_ones_name_starts_no_run_again(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.check_runs = [LINT, replace(LINT, id=11)]
    github.never_started = {LINT.id: BILLING}
    agent_runs.script = [lambda tools: "Nothing to fix here.", verdict()]
    assert cli.main(["apply", str(published)]) == 0
    agent_runs.forget()

    assert cli.main(["apply", str(published)]) == 0

    assert agent_runs.requests == []


def test_a_job_whose_details_cannot_be_read_is_a_failed_check(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.check_runs = [LINT]
    github.never_started = {LINT.id: GitError("gh failed: HTTP 403: Forbidden")}
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]

    assert cli.main(["apply", str(published)]) == 0

    assert '<ci_check name="lint"' in agent_runs.requests[0]
    assert read_log(published)["runs"][1]["ci_failures"] == ["lint"]

from __future__ import annotations

from collections.abc import Callable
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
    printed,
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
        "1 CI check(s) are still running: lint",
        f"Nothing to do. Pull request: {PULL_REQUEST_URL}",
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


CHECK = "ci/circleci: check"
IMAGE = "ci/circleci: image"
REQUIRED = f'[github]\nauto_merge = "M"\nrequired_checks = ["{CHECK}", "{IMAGE}"]\n'


def status(name: str, conclusion: str | None) -> Check:
    """A commit status, still running when it has no conclusion."""
    return Check(20, name, "completed" if conclusion else "in_progress", conclusion)


@pytest.mark.parametrize(
    ("statuses", "waits"),
    [
        pytest.param(
            [],
            f"Waiting for 2 required CI check(s) GitHub has not reported: "
            f"{CHECK}, {IMAGE}",
            id="none-reported",
        ),
        pytest.param(
            [status(CHECK, "success")],
            f"Waiting for 1 required CI check(s) GitHub has not reported: {IMAGE}",
            id="one-missing",
        ),
        pytest.param(
            [status(CHECK, "success"), status(IMAGE, None)],
            f"1 CI check(s) are still running: {IMAGE}",
            id="one-pending",
        ),
    ],
)
@pytest.mark.parametrize("others", [[], [LINT], [TESTS]], ids=["no", "failed", "green"])
def test_required_checks_that_have_not_passed_hold_the_pull_request(
    published: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    others: list[Check],
    statuses: list[Check],
    waits: str,
) -> None:
    configure(REQUIRED)
    github.check_runs = others
    github.check_statuses = statuses
    agent_runs.forget()
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert waits in printed(capsys.readouterr().out)
    assert github.drafts == []
    assert github.merges == []
    assert agent_runs.requests == []


def test_a_ready_pull_request_is_not_merged_while_a_required_check_is_missing(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure(REQUIRED)
    github.check_statuses = [status(CHECK, "success"), status(IMAGE, "success")]
    assert cli.main(["apply", str(published)]) == 0
    assert github.drafts == [False]
    # The required statuses are gone, as on a commit CI has not reached.
    github.check_statuses = []
    github.check_runs = [TESTS]

    assert cli.main(["apply", str(published)]) == 0

    assert github.merges == []


def test_required_checks_that_passed_are_green_whatever_the_others_say(
    published: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure(REQUIRED + f'skip_checks = ["{CHECK}"]\n')
    github.check_runs = [LINT, Check(5, "deploy", "in_progress", None)]
    github.check_statuses = [status(CHECK, "success"), status(IMAGE, "success")]
    agent_runs.forget()

    assert cli.main(["apply", str(published)]) == 0

    assert agent_runs.requests == []
    assert github.drafts == [False]


def test_only_a_failed_required_check_is_fixed(
    published: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(REQUIRED)
    github.check_runs = [LINT]
    github.check_statuses = [status(CHECK, "failure")]
    agent_runs.script = [lambda tools: "Nothing to fix here.", verdict()]

    assert cli.main(["apply", str(published)]) == 0

    assert read_log(published)["runs"][1]["ci_failures"] == [CHECK]
    assert github.drafts == []
    github.checks_ran_on(read_log(published)["head_commit"])
    agent_runs.forget()
    capsys.readouterr()

    # The failure is not worked on again, and the missing check is still named.
    assert cli.main(["apply", str(published)]) == 0

    assert agent_runs.requests == []
    assert github.drafts == []
    assert (
        f"Waiting for 1 required CI check(s) GitHub has not reported: {IMAGE}"
        in printed(capsys.readouterr().out)
    )

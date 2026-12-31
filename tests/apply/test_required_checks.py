"""Status checks the base branch requires count toward green before they report."""

from __future__ import annotations

from dataclasses import replace

import pytest
from fake_github import PASSED, PASSED_STATUS, FakeGitHub
from helpers import (
    PULL_REQUEST_URL,
    FakeAgentRuns,
    StoredPlan,
    configure,
    issue_at,
    printed,
    publish_first,
    read_log,
)

from wonka import cli
from wonka.git import (
    Check,
    GitError,
    PullRequestFile,
    RequiredCheck,
    UnavailableError,
)
from wonka.work.status import render
from wonka.workspace.issue import IssueLog

CIRCLECI = "ci/circleci: build"
CIRCLECI_APP = 18001
OTHER_APP = 18002
REQUIRED = RequiredCheck(CIRCLECI)
CIRCLECI_PASSED = Check(
    20, CIRCLECI, "completed", "success", integration_id=CIRCLECI_APP
)


@pytest.fixture
def published(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> StoredPlan:
    """A plan whose draft pull request is open, in a clone without workflows."""
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    return plan


def _status_comment(plan: StoredPlan) -> str:
    return render(IssueLog.load(issue_at(plan.parent)), None, "working", None)


def test_a_required_check_that_has_not_reported_keeps_the_draft(
    published: StoredPlan, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    github.check_runs = [PASSED]
    github.required = [REQUIRED]
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == []
    assert github.required_lookups == ["main"]
    assert printed(capsys.readouterr().out)[-1] == (
        f"Waiting for 1 CI check(s): {CIRCLECI}. Pull request: {PULL_REQUEST_URL}"
    )
    assert read_log(published)["checks_not_reported"] == [CIRCLECI]
    assert (
        f"**Waiting for required checks:** `{CIRCLECI}` has not reported on the "
        "pull request's latest commit yet." in _status_comment(published)
    )

    github.check_statuses = [replace(PASSED_STATUS, name=CIRCLECI)]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert "checks_not_reported" not in read_log(published)
    assert "Waiting for required checks" not in _status_comment(published)


def test_a_commit_with_no_checks_waits_for_its_required_ones(
    published: StoredPlan, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    github.required = [REQUIRED]
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == []
    assert "Its last run was clean" not in capsys.readouterr().out


def test_a_required_check_named_in_skip_checks_is_not_waited_for(
    published: StoredPlan, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(f'[github]\nskip_checks = ["{CIRCLECI}"]\n')
    github.required = [REQUIRED]
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    # With nothing else reported, the last run's evidence judges the commit.
    assert "Its last run was clean" in capsys.readouterr().out
    assert "checks_not_reported" not in read_log(published)


def test_a_required_check_of_one_app_is_met_by_a_status_an_app_posted(
    published: StoredPlan, github: FakeGitHub
) -> None:
    github.required = [RequiredCheck(CIRCLECI, CIRCLECI_APP)]
    github.check_statuses = [
        replace(PASSED_STATUS, name=CIRCLECI, integration_status=True)
    ]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]


def test_a_required_check_of_one_app_is_not_met_by_another_app_or_a_person(
    published: StoredPlan, github: FakeGitHub
) -> None:
    github.required = [RequiredCheck(CIRCLECI, CIRCLECI_APP)]
    github.check_runs = [replace(CIRCLECI_PASSED, integration_id=OTHER_APP)]
    github.check_statuses = [replace(PASSED_STATUS, name=CIRCLECI)]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == []
    assert read_log(published)["checks_not_reported"] == [CIRCLECI]

    github.check_runs = [CIRCLECI_PASSED]

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]


def test_a_ready_pull_request_is_not_merged_before_its_required_checks_report(
    published: StoredPlan, github: FakeGitHub
) -> None:
    configure('[github]\nauto_merge = "M"\n')
    github.pull_request_file_list = (PullRequestFile("feature.py", "added", 1, 0),)
    github.check_runs = [PASSED]
    assert cli.main(["apply", str(published)]) == 0
    assert github.drafts == [False]
    # The branch has required a check since, which has not reported yet.
    github.required = [REQUIRED]

    assert cli.main(["apply", str(published)]) == 0

    assert github.merges == []
    assert read_log(published)["status"] == "pr_open"

    github.check_runs = [PASSED, CIRCLECI_PASSED]

    assert cli.main(["apply", str(published)]) == 0

    assert len(github.merges) == 1


@pytest.mark.parametrize(
    "error",
    [
        UnavailableError("GitHub still answers with a server error (HTTP 502)"),
        GitError("gh failed: gh: API rate limit exceeded (HTTP 403)"),
    ],
)
def test_a_passing_failure_to_read_required_checks_keeps_the_draft(
    published: StoredPlan,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    error: GitError,
) -> None:
    github.check_runs = [PASSED]
    github.required = [REQUIRED]
    github.read_failures["required_checks"] = error
    capsys.readouterr()

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == []
    assert "Could not read the pull request's CI checks" in capsys.readouterr().err


def test_a_finished_pull_request_waits_for_no_required_check(
    published: StoredPlan, github: FakeGitHub
) -> None:
    github.required = [REQUIRED]
    assert cli.main(["apply", str(published)]) == 0
    assert "Waiting for required checks" in _status_comment(published)

    # A person who may bypass the protection merged it.
    IssueLog.load(issue_at(published.parent)).set(status="merged")

    assert "Waiting for required checks" not in _status_comment(published)


def test_required_checks_that_cannot_be_read_are_judged_as_before(
    published: StoredPlan, github: FakeGitHub
) -> None:
    github.check_runs = [PASSED]
    github.required = [REQUIRED]
    github.read_failures["required_checks"] = GitError(
        "gh failed: gh: Resource not accessible by integration (HTTP 403)"
    )

    assert cli.main(["apply", str(published)]) == 0

    assert github.drafts == [False]
    assert "checks_not_reported" not in read_log(published)

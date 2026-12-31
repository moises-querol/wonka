from __future__ import annotations

import json

import pytest
from fake_github import FakeGh

from wonka.bot import IDENTITY
from wonka.git import (
    GitError,
    UserAccount,
    github,
)
from wonka.git.github import GitHub

ACCOUNT = UserAccount(IDENTITY)


def test_checks_reads_every_page_of_a_commits_check_runs(gh: FakeGh) -> None:
    first = {
        "check_runs": [
            {
                "id": 1,
                "name": "lint",
                "status": "completed",
                "conclusion": "failure",
                "output": {"title": None, "summary": None},
                "app": {"slug": "github-actions"},
                "html_url": "https://github.com/acme/widgets/runs/1",
            }
        ]
    }
    second = {
        "check_runs": [
            {
                "id": 2,
                "name": "coverage",
                "status": "completed",
                "conclusion": "timed_out",
                "output": {"title": "Coverage", "summary": "Gave up."},
                "app": {"slug": "codecov"},
            },
            {"id": 3, "name": "tests", "status": "in_progress", "conclusion": None},
        ]
    }
    gh.responses = {
        "repos/acme/widgets/commits/abc123/check-runs?per_page=100": (
            json.dumps(first) + json.dumps(second)
        ),
        "repos/acme/widgets/commits/abc123/statuses?per_page=100": "[]",
    }

    lint, coverage, tests = GitHub(ACCOUNT).checks("acme/widgets", "abc123")

    assert all("--paginate" in call for call in gh.calls)
    assert (lint.failed, lint.pending, lint.has_log, lint.summary) == (
        True,
        False,
        True,
        "",
    )
    assert lint.details_url == "https://github.com/acme/widgets/runs/1"
    assert (coverage.failed, coverage.has_log) == (True, False)
    assert coverage.summary == "Coverage\nGave up."
    assert (tests.failed, tests.pending) == (False, True)


def test_checks_reads_the_latest_commit_status_of_each_context(gh: FakeGh) -> None:
    gh.responses = {
        "repos/acme/widgets/commits/abc123/check-runs?per_page=100": json.dumps(
            {"check_runs": []}
        ),
        "repos/acme/widgets/commits/abc123/statuses?per_page=100": json.dumps(
            [
                {
                    "id": 11,
                    "context": "ci/build",
                    "state": "success",
                    "description": "Built it",
                    "target_url": "https://ci.example.com/builds/11",
                },
                {
                    "id": 12,
                    "context": "ci/deploy",
                    "state": "failure",
                    "description": "Deploy failed",
                    "target_url": "https://ci.example.com/builds/12",
                },
                {
                    "id": 13,
                    "context": "ci/lint",
                    "state": "error",
                    "description": "Lint errored",
                    "target_url": "https://ci.example.com/builds/13",
                },
                {
                    "id": 14,
                    "context": "ci/e2e",
                    "state": "pending",
                    "description": "E2E is running",
                    "target_url": "https://ci.example.com/builds/14",
                },
                {
                    "id": 10,
                    "context": "ci/build",
                    "state": "failure",
                    "description": "An older build",
                },
                {"id": 15, "context": "", "state": "success"},
            ]
        ),
    }

    build, deploy, lint, e2e = GitHub(ACCOUNT).checks("acme/widgets", "abc123")

    assert all("--paginate" in call for call in gh.calls)
    assert len(gh.calls) == 2
    assert [check.name for check in (build, deploy, lint, e2e)] == [
        "ci/build",
        "ci/deploy",
        "ci/lint",
        "ci/e2e",
    ]
    assert (build.passed, build.summary, build.details_url) == (
        True,
        "Built it",
        "https://ci.example.com/builds/11",
    )
    assert (deploy.failed, deploy.conclusion) == (True, "failure")
    assert (lint.failed, lint.conclusion) == (True, "failure")
    assert (e2e.pending, e2e.conclusion) == (True, None)
    assert all(check.has_log is False for check in (build, deploy, lint, e2e))


JOB = "repos/acme/widgets/actions/jobs/1"
ANNOTATIONS = "repos/acme/widgets/check-runs/1/annotations?per_page=100"
REFUSED_JOB = github.Check(1, "lint", "completed", "failure", has_log=True)


@pytest.mark.parametrize(
    ("annotations", "reason"),
    [
        ([{"message": "The job was not started."}], "The job was not started."),
        ([{"message": "One."}, {"message": None}, {"message": "Two."}], "One.\nTwo."),
        ([], ""),
    ],
)
def test_a_job_without_steps_never_started_for_the_reason_it_is_annotated_with(
    gh: FakeGh, annotations: list[dict[str, str | None]], reason: str
) -> None:
    gh.responses = {
        JOB: json.dumps({"id": 1, "steps": []}),
        ANNOTATIONS: json.dumps(annotations),
    }

    assert GitHub(ACCOUNT).why_never_started("acme/widgets", REFUSED_JOB) == reason


def test_a_job_with_steps_started(gh: FakeGh) -> None:
    gh.responses = {JOB: json.dumps({"id": 1, "steps": [{"name": "Set up job"}]})}

    assert GitHub(ACCOUNT).why_never_started("acme/widgets", REFUSED_JOB) is None


def test_a_job_whose_steps_github_leaves_out_cannot_be_read(gh: FakeGh) -> None:
    gh.responses = {JOB: json.dumps({"id": 1})}

    with pytest.raises(GitError, match="lint"):
        GitHub(ACCOUNT).why_never_started("acme/widgets", REFUSED_JOB)


def test_check_log_keeps_what_leads_up_to_the_last_error(gh: FakeGh) -> None:
    lines = [
        "2026-10-14T10:00:00.1234567Z ##[group]Run make lint",
        *[f"2026-10-14T10:00:01.0000000Z noise {number}" for number in range(1000)],
        "2026-10-14T10:00:02.0000000Z feature.py:1:1: E501 line too long",
        "2026-10-14T10:00:02.5000000Z ##[error]Process completed with exit code 1.",
        "2026-10-14T10:00:03.0000000Z Post job cleanup.",
        "2026-10-14T10:00:03.5000000Z Cleaning up orphan processes",
    ]
    gh.responses = {"repos/acme/widgets/actions/jobs/1/logs": "\n".join(lines)}
    check = github.Check(1, "lint", "completed", "failure", has_log=True)

    excerpt = GitHub(ACCOUNT).check_log("acme/widgets", check)

    assert excerpt.endswith(
        "feature.py:1:1: E501 line too long\n"
        "##[error]Process completed with exit code 1."
    )
    assert "2026-10-14" not in excerpt
    assert "Run make lint" not in excerpt
    assert len(excerpt) <= github.MAX_LOG_CHARS


def test_check_log_without_an_error_marker_is_its_end(gh: FakeGh) -> None:
    gh.responses = {"repos/acme/widgets/actions/jobs/1/logs": "first\nlast\n"}
    check = github.Check(1, "lint", "completed", "failure", has_log=True)

    assert GitHub(ACCOUNT).check_log("acme/widgets", check) == "first\nlast"

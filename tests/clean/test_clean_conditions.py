"""`wonka clean` learns each open pull request's condition from its lookups."""

from __future__ import annotations

from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import write_log

from wonka import cli, settings
from wonka.git import Check, Comment, GitError, IssueReference, PullRequest
from wonka.store import PullRequestCondition
from wonka.workspace.log import LOG_VERSION

ISSUE = IssueReference("acme", "widgets", 42)
HEAD = "b" * 40


def _review(author: str, state: str) -> Comment:
    return Comment(
        1, "review", author, "MEMBER", "", "2026-12-08T10:00:00Z", state=state
    )


@pytest.fixture
def open_pull_request(tmp_path: Path, github: FakeGitHub) -> FakeGitHub:
    """Issue 42 with its pull request 7 open on GitHub."""
    folder = tmp_path / "workspace" / "acme" / "widgets" / "42"
    (folder / "repo").mkdir(parents=True)
    write_log(
        folder,
        {
            "version": LOG_VERSION,
            "repository": "acme/widgets",
            "status": "pr_open",
            "pull_request": {"number": 7, "url": "https://example/pr"},
        },
    )
    github.pull_request_states[7] = "open"
    github.open_pull_requests = [
        PullRequest(7, "https://example/pr", head_commit=HEAD, mergeable=False)
    ]
    return github


def _condition() -> tuple[object, ...]:
    condition = settings.workspace_store().pull_request_condition(ISSUE)
    assert condition is not None
    return (condition.checks, condition.review, condition.mergeable)


@pytest.mark.parametrize(
    ("checks", "reviews", "mergeable", "expected"),
    [
        (
            [Check(1, "tests", "completed", "success")],
            [_review("ana", "APPROVED")],
            True,
            ("passing", "approved", "clean"),
        ),
        (
            [
                Check(1, "tests", "completed", "success"),
                Check(2, "lint", "completed", "failure"),
            ],
            [_review("ana", "APPROVED"), _review("bo", "CHANGES_REQUESTED")],
            False,
            ("failing", "changes_requested", "conflict"),
        ),
        (
            [Check(1, "tests", "in_progress", None)],
            [_review("ana", "CHANGES_REQUESTED"), _review("ana", "DISMISSED")],
            None,
            ("pending", "none", "unknown"),
        ),
        (
            [Check(1, "tests", "completed", "success")],
            [_review("ana", "CHANGES_REQUESTED"), _review("ana", "COMMENTED")],
            True,
            ("passing", "changes_requested", "clean"),
        ),
    ],
)
def test_clean_learns_the_checks_review_and_mergeability(
    open_pull_request: FakeGitHub,
    checks: list[Check],
    reviews: list[Comment],
    mergeable: bool | None,
    expected: tuple[object, ...],
) -> None:
    open_pull_request.checks_by_commit[HEAD] = checks
    open_pull_request.review_summaries = reviews
    open_pull_request.open_pull_requests[0] = PullRequest(
        7, "https://example/pr", head_commit=HEAD, mergeable=mergeable
    )

    assert cli.main(["clean"]) == 0

    assert _condition() == expected
    assert open_pull_request.checked_commits == [HEAD]


def test_clean_replaces_what_serve_learned(open_pull_request: FakeGitHub) -> None:
    settings.workspace_store().learn_pull_request(
        ISSUE,
        7,
        lambda condition: condition.learned("2026-12-08T09:00:00+00:00", "failing"),
    )
    open_pull_request.checks_by_commit[HEAD] = [Check(1, "t", "completed", "success")]

    assert cli.main(["clean"]) == 0

    assert _condition() == ("passing", "none", "conflict")


def test_a_failed_lookup_is_printed_and_learns_nothing(
    open_pull_request: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    open_pull_request.checks_error = GitError("gh failed: HTTP 502")

    assert cli.main(["clean"]) == 0

    assert (
        "WARNING acme/widgets#42 Could not read the pull request's condition: "
        "gh failed: HTTP 502"
    ) in capsys.readouterr().out
    assert settings.workspace_store().pull_request_condition(ISSUE) is None


def test_a_finished_pull_request_is_not_looked_up_for_its_condition(
    open_pull_request: FakeGitHub,
) -> None:
    open_pull_request.pull_request_states[7] = "closed"

    assert cli.main(["clean"]) == 0

    assert open_pull_request.checked_commits == []
    assert settings.workspace_store().pull_request_condition(ISSUE) is None


def test_a_condition_age_is_when_it_changed() -> None:
    condition = PullRequestCondition(checks="passing", checks_at="earlier")

    assert condition.learned("now", checks="passing") == condition
    assert condition.learned("now", checks="failing").checks_at == "now"

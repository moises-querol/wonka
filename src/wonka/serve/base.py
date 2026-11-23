"""Base-branch CI results, reported outside the issue queue.

A completed check suite or a final commit status on the base branch concerns
no issue of Wonka's, so it is handled before the queue: it opens one marker
issue while the branch is red, comments on it while it stays red, and comments
on and closes it once the branch is green. Auto-merge reads the branch's checks
itself; the marker label only spares its issue the baseline.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence

from wonka import bot
from wonka.git import (
    Check,
    GitError,
    GitHub,
    IssueReference,
    LabelledIssue,
    PullRequest,
)
from wonka.serve.events import Payload, final_status_branches, payload_slug
from wonka.settings import is_skipped_check

logger = logging.getLogger(__name__)

# A failing commit as Wonka words it, read back so one is never reported twice.
# Any other commit a marker issue names, such as a green one, was not reported.
_REPORTED = re.compile(r"fails its checks(?:: | at commit )([0-9a-f]{40})")


def marker_label(prefix: str) -> str:
    """Return the label that marks the issue reporting the base branch."""
    return f"{prefix}base-broken"


def base_delivery(
    github: GitHub,
    payload: Payload,
    base: str | None,
    marker: str,
    wonka_label: str,
) -> str | None:
    """Report a completed base-branch suite or a final status; return what to print.

    Returns None when the delivery is not a completed suite or a final status
    on the base branch, has no checks, or has nothing new to say. Raises
    `GitError` when the branch's checks cannot be read.
    """
    branch = base or _default_branch(payload)
    if not branch or not (
        _is_completed_on(payload, branch) or _is_final_status_on(payload, branch)
    ):
        return None
    slug = payload_slug(payload)
    if slug is None:
        return None
    # A failed read raises, so the delivery is tried again; a failed report is
    # not, since what it wrote before it failed would be written twice.
    commit = github.latest_commit(slug, branch)
    checks = [
        check
        for check in github.checks(slug, commit)
        if not is_skipped_check(check.name)
    ]
    if not checks:
        return None
    failed = [check for check in checks if check.failed]
    try:
        if failed:
            return _report_failure(github, slug, branch, commit, failed, marker)
        if not all(check.passed for check in checks):
            return None
        return _report_green(github, slug, commit, marker, wonka_label)
    except GitError as error:
        logger.debug("base: could not report the base branch's checks: %s", error)
        return f"the base branch's checks could not be reported: {error}"


def _report_failure(
    github: GitHub,
    slug: str,
    branch: str,
    commit: str,
    failed: Sequence[Check],
    marker: str,
) -> str | None:
    """Comment on or open the marker issue for a base branch that still fails."""
    # One listing of every marker issue serves both the reported check and the
    # open issue; the listing sorts by number, as `_open_marker` does.
    issues = github.labelled_issues(slug, marker, state="all")
    if _was_reported(github, issues, commit):
        return None
    open_issue = next((issue.reference for issue in issues if issue.open), None)
    if open_issue is not None:
        github.add_comment(
            slug,
            open_issue.number,
            bot.signed_reply(
                _still_failing_text(branch, commit), github.account.name()
            ),
        )
        return f"{open_issue.url}: the base branch still fails at {commit}"
    body = _failure_body(
        branch, commit, failed, github.pull_requests_for_commit(slug, commit)
    )
    reference = github.create_issue(slug, _failure_title(branch), body)
    github.add_label(slug, reference.number, marker)
    return f"{reference.url}: the base branch's failed checks"


def _report_green(
    github: GitHub, slug: str, commit: str, marker: str, wonka_label: str
) -> str | None:
    """Comment on the open marker issue and close it unless a person took it."""
    open_issue = _open_marker(github, slug, marker)
    if open_issue is None:
        return None
    github.add_comment(
        slug,
        open_issue.number,
        bot.signed_reply(
            f"The base branch passes every check again at commit {commit}.",
            github.account.name(),
        ),
    )
    if wonka_label in github.issue_details(open_issue).labels:
        return (
            f"{open_issue.url}: the base branch passes at {commit}, and it stays open"
        )
    github.close_issue(slug, open_issue.number)
    return f"{open_issue.url}: the base branch passes at {commit}, so it is closed"


def _was_reported(github: GitHub, issues: Sequence[LabelledIssue], commit: str) -> bool:
    """Tell whether a marker issue, open or closed, reported the commit as failing.

    Bodies come with the listing, so they are read first; then the comments of
    the open issues, then those of the closed ones, newest first, skipping any
    issue without comments.
    """
    if any(_names_failing(issue.body, commit) for issue in issues):
        return True
    closed = sorted(
        (issue for issue in issues if not issue.open),
        key=lambda issue: issue.reference.number,
        reverse=True,
    )
    for issue in [*(issue for issue in issues if issue.open), *closed]:
        if issue.comments and any(
            _names_failing(comment.body, commit)
            for comment in github.issue_comments(issue.reference)
        ):
            return True
    return False


def _names_failing(text: str, commit: str) -> bool:
    return commit in _REPORTED.findall(text)


def _open_marker(github: GitHub, slug: str, marker: str) -> IssueReference | None:
    """Return the open issue carrying the marker label, if there is one."""
    found = github.labelled_issues(slug, marker)
    return found[0].reference if found else None


def _failure_title(branch: str) -> str:
    return f"The base branch `{branch}` has failing checks"


def _failure_body(
    branch: str,
    commit: str,
    failed: Sequence[Check],
    pull_requests: Sequence[PullRequest],
) -> str:
    """Build the fixed text that names the commit, checks, and pull request."""
    lines = [
        f"The latest commit on the base branch `{branch}` fails its checks: {commit}.",
        "",
        "Failing checks:",
    ]
    for check in failed:
        link = f": {check.html_url}" if check.html_url else ""
        lines.append(f"- `{check.name}`{link}")
    if pull_requests:
        lines.extend(["", f"Pull request: {pull_requests[0].url}"])
    lines.extend(
        [
            "",
            "A failed check may have nothing to do with this commit or pull request.",
        ]
    )
    return "\n".join(lines)


def _still_failing_text(branch: str, commit: str) -> str:
    return (
        f"The base branch `{branch}` still fails its checks at commit {commit}. "
        "This says nothing about whether that commit or its pull request caused "
        "the failure; the first comment lists the checks that failed."
    )


def _is_completed_on(payload: Payload, branch: str) -> bool:
    suite = payload.get("check_suite") or {}
    return payload.get("action") == "completed" and suite.get("head_branch") == branch


def _is_final_status_on(payload: Payload, branch: str) -> bool:
    return branch in final_status_branches(payload)


def _default_branch(payload: Payload) -> str:
    repository = payload.get("repository") or {}
    return str(repository.get("default_branch") or "")

"""CI checks on the issue's pull request: which failed on the work Wonka pushed."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from wonka import prompts
from wonka.git import Check, GitError, GitHub, PullRequest
from wonka.judged_checks import judged_checks
from wonka.workspace.issue import IssueLog

MAX_LOGGED_CHECKS = 5
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CiReview:
    """The checks of the pull request that failed and those still running.

    Only the checks `judged_checks` keeps count. `passed` says whether all of
    them on the pull request's head passed, and is vacuously true when there
    are none, so `has_checks` says whether GitHub reported any check on the
    head, those that do not count included. `missing` holds the names of
    `required_checks` not reported on it, and `passed` is false while there
    are any. `unreadable` is why the checks could not be read, if they could
    not.
    """

    failed: list[Check] = field(default_factory=list)
    pending: list[Check] = field(default_factory=list)
    passed: bool = False
    has_checks: bool = False
    missing: tuple[str, ...] = ()
    unreadable: str = ""


def checks_text(checks: Sequence[Check]) -> str:
    """Render failed checks with what GitHub reports about each failure."""
    pieces: list[str] = []
    for check in checks:
        details: list[str] = []
        if check.summary:
            details.append(check.summary)
        if check.html_url:
            details.append(check.html_url)
        if check.log:
            details.append(f"End of its log:\n{check.log}")
        text = "\n".join(details) or "GitHub reports no output for it."
        pieces.append(
            prompts.fence(
                "ci_check", text, name=check.name, conclusion=check.conclusion or ""
            )
        )
    return "\n\n".join(pieces)


def _log(github: GitHub, slug: str, check: Check) -> str:
    """Read a failed job's log; a log that cannot be read is left out."""
    try:
        return github.check_log(slug, check)
    except GitError as error:
        logger.debug("checks: no log for %s: %s", check.name, error)
        return ""


def review_ci(
    *, github: GitHub, slug: str, pull_request: PullRequest | None, log: IssueLog
) -> CiReview:
    """Read the checks of the pull request's head and keep those needing work.

    The head is judged whoever pushed it, Wonka or a person or GitHub updating
    the branch, since only those who may write to the repository can. Checks
    already worked on once are not taken up again, and neither are checks the
    token may not read or those `judged_checks` leaves out.
    """
    commit = pull_request.head_commit if pull_request else ""
    if not commit:
        return CiReview()
    try:
        checks = github.checks(slug, commit)
    except GitError as error:
        logger.debug("checks: could not be read: %s", error)
        return CiReview(unreadable=str(error))
    has_checks = bool(checks)
    judged = judged_checks(checks)
    if commit == log.data.get("ci_reviewed_commit"):
        logger.debug("checks: those of %s were already worked on", commit[:7])
        return CiReview(
            passed=judged.passed, has_checks=has_checks, missing=judged.missing
        )
    failed = judged.failed
    pending = judged.pending
    logger.debug(
        "checks: %d failed, %d still running on %s",
        len(failed),
        len(pending),
        commit[:7],
    )
    for position, check in enumerate(failed[:MAX_LOGGED_CHECKS]):
        if check.actions:
            failed[position] = replace(check, log=_log(github, slug, check))
    return CiReview(failed, pending, judged.passed, has_checks, judged.missing)


def mark_reviewed(log: IssueLog, pull_request: PullRequest | None) -> None:
    """Record the commit whose failed checks were worked on.

    A run that could not fix them leaves the commit as it is, and without this
    every later call would start the same run again.
    """
    if pull_request and pull_request.head_commit:
        log.set(ci_reviewed_commit=pull_request.head_commit)

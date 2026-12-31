"""CI checks on the issue's pull request: which failed on the work Wonka pushed."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from wonka import prompts
from wonka.git import (
    Check,
    Forge,
    GitError,
    PullRequest,
    RequiredCheck,
    is_passing,
)
from wonka.git.records import EXPECTED_STATUS
from wonka.settings import is_skipped_check
from wonka.workspace.issue import IssueLog
from wonka.workspace.log import Run

MAX_LOGGED_CHECKS = 5
NOT_REPORTED = "The base branch requires it, and it has not reported on this commit."
# A required check that has not reported has no run, so no id of its own.
_NO_RUN_ID = 0
# How a run ends that marks the commit whose failed checks it worked on.
_MARKED_OUTCOMES = ("published", "stalled")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CiReview:
    """The checks of the pull request that failed and those still running.

    `passed` says whether every check on the pull request's head that
    `skip_checks` does not name passed, and is vacuously true when there are
    none, so `has_checks` says whether GitHub reported any check on the head,
    skipped ones included, or the base branch requires one that has not
    reported and is not skipped. Such a check is pending. `unreadable` is why
    the checks could not be read, if they could not. `unfixed` holds the
    failed checks a run already worked on, which start no other run. `blocked`
    holds the Actions jobs GitHub failed without starting, each with GitHub's
    reason as its summary: no change to the code can fix them, so they start no
    run, and they are not passed either.
    """

    failed: list[Check] = field(default_factory=list)
    pending: list[Check] = field(default_factory=list)
    passed: bool = False
    has_checks: bool = False
    unreadable: str = ""
    unfixed: list[Check] = field(default_factory=list)
    blocked: list[Check] = field(default_factory=list)


def checks_text(checks: Sequence[Check]) -> str:
    """Render failed checks with what GitHub reports about each failure."""
    pieces: list[str] = []
    for check in checks:
        details: list[str] = []
        if check.summary:
            details.append(check.summary)
        if check.details_url:
            details.append(check.details_url)
        if check.log:
            details.append(f"End of its log:\n{check.log}")
        text = "\n".join(details) or "The forge reports no output for it."
        pieces.append(
            prompts.fence(
                "ci_check", text, name=check.name, conclusion=check.conclusion or ""
            )
        )
    return "\n\n".join(pieces)


def _log(github: Forge, slug: str, check: Check) -> str:
    """Read a failed job's log; a log that cannot be read is left out."""
    try:
        return github.check_log(slug, check)
    except GitError as error:
        logger.debug("checks: no log for %s: %s", check.name, error)
        return ""


def _why_blocked(github: Forge, slug: str, check: Check) -> str | None:
    """Why GitHub never started a failed check's job, or None for any other failure.

    A job whose details cannot be read counts as one that ran and failed.
    """
    if not check.has_log:
        return None
    try:
        return github.why_never_started(slug, check)
    except GitError as error:
        logger.debug("checks: no job details for %s: %s", check.name, error)
        return None


def _split_blocked(
    github: Forge, slug: str, failures: Sequence[Check]
) -> tuple[list[Check], list[Check]]:
    """Part the checks that ran and failed from the jobs that never started."""
    failed: list[Check] = []
    blocked: list[Check] = []
    for check in failures:
        reason = _why_blocked(github, slug, check)
        if reason is None:
            failed.append(check)
        else:
            blocked.append(replace(check, summary=reason))
    return failed, blocked


def _blocked_at_last_fix(log: IssueLog) -> set[str]:
    """The jobs that had not started when a run last worked on failed checks.

    That run marked the whole commit as worked on, but not these jobs, so one
    that has since run and failed on the same commit is still to be fixed.
    """
    for run in reversed(log.data["runs"]):
        if run.get("ci_failures") and run["outcome"] in _MARKED_OUTCOMES:
            return set(run.get("ci_blocked", []))
    return set()


def record_checks(run: Run, ci: CiReview) -> None:
    """Record in a run the failed checks it works on and the jobs it leaves out.

    A blocked job that shares its name with a failed one is not recorded, since
    a later call could not tell the two apart and would fix the failed one again.
    """
    if not ci.failed:
        return
    names = [check.name for check in ci.failed]
    run["ci_failures"] = names
    blocked = [check.name for check in ci.blocked if check.name not in names]
    if blocked:
        run["ci_blocked"] = blocked


def _required(github: Forge, slug: str, base: str) -> tuple[RequiredCheck, ...]:
    """Read the checks the base branch requires; ones it may not read require none.

    A failure of the network or of GitHub is raised: it says nothing about what
    the branch requires, and the next call can read it.
    """
    try:
        return github.required_checks(slug, base)
    except GitError as error:
        if is_passing(error):
            raise
        logger.debug("checks: those %s requires could not be read: %s", base, error)
        return ()


def _not_reported(
    checks: Sequence[Check], required: Sequence[RequiredCheck]
) -> list[Check]:
    """A pending check for each required one no check on the commit meets."""
    return [
        Check(_NO_RUN_ID, wanted.name, EXPECTED_STATUS, None, summary=NOT_REPORTED)
        for wanted in required
        if not any(wanted.met_by(check) for check in checks)
        and not is_skipped_check(wanted.name)
    ]


def _record_not_reported(log: IssueLog, missing: Sequence[Check]) -> None:
    """Keep the names of required checks not reported yet, for the status comment."""
    names = [check.name for check in missing]
    if names == log.data.get("checks_not_reported", []):
        return
    if names:
        log.set(checks_not_reported=names)
    else:
        log.data.pop("checks_not_reported", None)
        log.save()


def review_ci(
    *,
    github: Forge,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    base: str,
) -> CiReview:
    """Read the checks of the pull request's head and keep those needing work.

    The head is judged whoever pushed it, Wonka or a person or GitHub updating
    the branch, since only those who may write to the repository can. Checks
    already worked on once are not taken up again, and neither are checks the
    token may not read or those `skip_checks` of `[github]` names. A check the
    `base` branch requires counts as pending until it reports. A job GitHub
    never started is blocked instead of failed, until a re-run starts it.
    """
    commit = pull_request.head_commit if pull_request else ""
    if not commit:
        return CiReview()
    try:
        checks = github.checks(slug, commit)
        required = _required(github, slug, base)
    except GitError as error:
        logger.debug("checks: could not be read: %s", error)
        return CiReview(unreadable=str(error))
    missing = _not_reported(checks, required)
    _record_not_reported(log, missing)
    has_checks = bool(checks or missing)
    checks = (
        *(check for check in checks if not is_skipped_check(check.name)),
        *missing,
    )
    passed = all(check.passed for check in checks)
    failed, blocked = _split_blocked(
        github, slug, [check for check in checks if check.failed]
    )
    unfixed: list[Check] = []
    if commit == log.data.get("ci_reviewed_commit"):
        started = _blocked_at_last_fix(log)
        unfixed = [check for check in failed if check.name not in started]
        failed = [check for check in failed if check.name in started]
        if not failed:
            logger.debug("checks: those of %s were already worked on", commit[:7])
            return CiReview(
                passed=passed, has_checks=has_checks, unfixed=unfixed, blocked=blocked
            )
    pending = [check for check in checks if check.pending]
    logger.debug(
        "checks: %d failed, %d never started, %d still running on %s",
        len(failed),
        len(blocked),
        len(pending),
        commit[:7],
    )
    for position, check in enumerate(failed[:MAX_LOGGED_CHECKS]):
        if check.has_log:
            failed[position] = replace(check, log=_log(github, slug, check))
    return CiReview(
        failed, pending, passed, has_checks, unfixed=unfixed, blocked=blocked
    )


def mark_reviewed(log: IssueLog, pull_request: PullRequest | None) -> None:
    """Record the commit whose failed checks were worked on.

    A run that could not fix them leaves the commit as it is, and without this
    every later call would start the same run again.
    """
    if pull_request and pull_request.head_commit:
        log.set(ci_reviewed_commit=pull_request.head_commit)

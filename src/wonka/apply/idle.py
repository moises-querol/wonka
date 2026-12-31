"""What a call with nothing to do says, and the drafts it marks ready or merges."""

from __future__ import annotations

from collections.abc import Sequence

from wonka.apply.ci_review import CiReview
from wonka.apply.comments import CommentCheck
from wonka.apply.draft import awaits_green, measure, merge, no_checks_passed, release
from wonka.apply.ending import record_merge
from wonka.apply.learn import learn_merged
from wonka.git import Check, Forge, PullRequest, Repository
from wonka.workspace.issue import IssueLog

_NO_REASON = "GitHub gives no reason."


def _green(
    repository: Repository,
    pull_request: PullRequest | None,
    log: IssueLog,
    ci: CiReview,
) -> tuple[bool, str]:
    """Whether the pull request's head counts as green, and why not when it does not.

    Checks that could not be read are not judged. A head with no checks to
    report is judged from the log of the run that made it.
    """
    if pull_request is None or ci.unreadable or ci.has_checks:
        return ci.passed, ""
    return no_checks_passed(repository, pull_request, log)


def report_idle(
    github: Forge,
    repository: Repository,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    comments: CommentCheck,
    ci: CiReview,
    plan: str,
) -> None:
    """Say why a call has nothing to do, marking a green draft ready and merging.

    The pull request's change is measured first, so the issue's size label
    follows the work as it changes.

    A commit GitHub reports no checks for is judged by the log of the run that
    made it, and the condition that blocks it is printed. A pull request the
    policy merges is reported instead of the idle message.
    """
    # A pull request that is no longer open is still the one in the log.
    recorded = log.data.get("pull_request", {}).get("url", "none")
    url = pull_request.url if pull_request else recorded
    if comments.skipped:
        count = len(comments.skipped)
        print(f"Checked {count} new comment(s); none asks for a change.")
    measure(github, slug, pull_request, log)
    passed, blocked = _green(repository, pull_request, log, ci)
    released = release(github, repository, slug, pull_request, log, passed)
    if released:
        evidence = "Every check passed" if ci.has_checks else "Its last run was clean"
        print(f"{evidence}; marked the pull request ready for review.")
    merged = merge(github, repository, slug, pull_request, log, passed, plan)
    if merged == "merged":
        print(f"Merged the pull request: {url}")
        learn_merged(log.workspace, log, github.terms)
        record_merge(github, log.workspace, log)
        return
    if merged == "queued":
        print(f"Added the pull request to the merge queue: {url}")
        return
    if blocked and pull_request and awaits_green(log, pull_request):
        print(f"Not marking the pull request ready or merging: {blocked}.")
    if (
        passed
        and pull_request
        and pull_request.draft
        and log.data.get("draft_state") == "manual"
    ):
        print(
            "Not marking the pull request ready: a person changed its draft "
            "state, so marking it ready is left to them."
        )
    ready = released or (pull_request is not None and not pull_request.draft)
    if ci.blocked:
        print(_blocked_text(ci.blocked, url))
        if not ci.pending and not ci.unfixed:
            return
    print(_waits_for(ci, ready, passed, url))


def _blocked_text(blocked: Sequence[Check], url: str) -> str:
    """Name the jobs GitHub never started, each with GitHub's reason on one line."""
    reasons = [
        f"- {check.name}: {' '.join(check.summary.split()) or _NO_REASON}"
        for check in blocked
    ]
    return "\n".join(
        [
            f"Waiting for a person: GitHub never started {len(blocked)} CI job(s), "
            "which no change to the code can fix. Re-run them once the cause is "
            f"gone. Pull request: {url}",
            *reasons,
        ]
    )


def _waits_for(ci: CiReview, ready: bool, passed: bool, url: str) -> str:
    """Say what the issue waits for, as far as this call already knows.

    `ready` says whether the pull request is open and no draft. Neither a
    draft nor a head whose checks did not pass is said to wait for review.
    """
    if ci.pending:
        names = ", ".join(check.name for check in ci.pending)
        return (
            f"Waiting for {len(ci.pending)} CI check(s): {names}. Pull request: {url}"
        )
    if ci.unfixed:
        names = ", ".join(check.name for check in ci.unfixed)
        return (
            f"Waiting for a person: {len(ci.unfixed)} CI check(s) still fail after "
            f"Wonka worked on them: {names}. Re-run them or push a commit. "
            f"Pull request: {url}"
        )
    if ready and passed:
        return f"Waiting for review: {url}"
    return f"Nothing to do. Pull request: {url}"

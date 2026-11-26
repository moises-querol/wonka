"""Whether the issue's pull request is a draft: one until its work is green."""

from __future__ import annotations

import logging
from typing import Literal

from wonka.apply.merge_queue import enqueue
from wonka.apply.read_check import is_open
from wonka.config import YOLO
from wonka.git import Comment, GitError, GitHub, PullRequest, Repository
from wonka.plan.sections import SIZES, amended, for_a_person
from wonka.profiles import measured_size, merged_profile
from wonka.settings import auto_merge, draft_mode, is_skipped_check, squash_on_ready
from wonka.workspace.audit import last_review, last_tests
from wonka.workspace.issue import IssueLog

logger = logging.getLogger(__name__)


def _managed(log: IssueLog, pull_request: PullRequest) -> bool:
    """Whether Wonka still decides if the pull request is a draft.

    It does with `draft = "until-green"`, until a person changes the state
    Wonka last set; from then on the state is theirs. A state GitHub applied
    while answering Wonka's change with an error, such as an HTTP 502, is
    still Wonka's, so it is recorded instead of handed to a person.
    """
    if draft_mode() != "until-green":
        return False
    actual = "draft" if pull_request.draft else "ready"
    state = log.data.get("draft_state", actual)
    if state == "manual":
        return False
    if state != actual and log.data.get("draft_pending") == actual:
        logger.debug("draft: GitHub applied the change it reported as failed")
        log.set(draft_state=actual, draft_pending=None)
        return True
    if state != actual:
        logger.debug("draft: a person changed it, so Wonka leaves it alone")
        log.set(draft_state="manual")
        return False
    return True


def no_checks_passed(
    repository: Repository, pull_request: PullRequest, log: IssueLog
) -> tuple[bool, str]:
    """Judge a commit GitHub reports no checks for by the run that made it.

    Returns whether the log's evidence lets the commit count as green, and the
    condition that blocks it when it does not. Where the clone has CI
    workflows, the checks may not have registered yet, so nothing is assumed;
    otherwise the last run must have published cleanly on the pull request's
    latest commit, with its tests and review passing.
    """
    if repository.has_workflows():
        return False, (
            "its CI has not started yet; if its workflows do not run on pull "
            "requests, a person has to act"
        )
    run = log.data["runs"][-1]
    if run["outcome"] != "published":
        return False, "its last run did not publish"
    if run.get("error"):
        return False, "its last run ended with an error"
    if run.get("failure"):
        return False, "its last run stopped unfinished"
    tests = last_tests(run)
    if tests is None or tests["exit_code"] != 0:
        return False, "its last tests did not pass"
    review = last_review(run)
    if review is None or not review["passed"]:
        return False, "its last review did not pass"
    if log.data.get("head_commit") != pull_request.head_commit:
        return False, "the commit it recorded is not the pull request's latest"
    return True, ""


def awaits_green(log: IssueLog, pull_request: PullRequest) -> bool:
    """Whether Wonka would mark the pull request ready or merge it once green."""
    return _managed(log, pull_request) and (
        pull_request.draft or auto_merge() != "never"
    )


def _set_draft(
    github: GitHub, slug: str, pull_request: PullRequest, log: IssueLog, draft: bool
) -> None:
    """Change the draft state, recording the target first in case the call errs."""
    target: Literal["draft", "ready"] = "draft" if draft else "ready"
    log.set(draft_pending=target)
    github.set_draft(slug, pull_request, draft)
    log.set(draft_state=target, draft_pending=None)


def hold(
    github: GitHub, slug: str, pull_request: PullRequest | None, log: IssueLog
) -> None:
    """Turn a pull request back into a draft while a run works on it again."""
    if pull_request is None or not _managed(log, pull_request) or pull_request.draft:
        return
    logger.debug("draft: turning pull request #%d into a draft", pull_request.number)
    _set_draft(github, slug, pull_request, log, True)


def _squash(repository: Repository, pull_request: PullRequest, log: IssueLog) -> None:
    """Fold the branch into one commit titled like the pull request, and push it.

    Only the first time it is marked ready: from then on reviewers have seen
    its commits, and later fixes stay separate on top. The squashed commit
    has the files whose checks passed, so it is marked ready without waiting
    for its own checks; a clone whose files differ from the pull request's
    head, such as one that rebased a merge GitHub made, is not squashed.
    """
    if (
        squash_on_ready()
        and not log.data.get("squashed")
        and repository.tree() == repository.tree(pull_request.head_commit)
        and repository.squash(pull_request.title)
    ):
        logger.debug("draft: squashed pull request #%d", pull_request.number)
        repository.push()
        log.set(head_commit=repository.head_commit())
    log.set(squashed=True)


def release(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    passed: bool,
) -> bool:
    """Mark a draft ready for review once every check on its head passed.

    Work that stalled unfinished stays a draft until a later run finishes it,
    and one whose read check is open stays a draft until a person passes it.
    Returns whether it was marked ready.
    """
    if (
        pull_request is None
        or not pull_request.draft
        or not passed
        or log.data["runs"][-1]["outcome"] != "published"
        or is_open(log)
        or not _managed(log, pull_request)
    ):
        return False
    _squash(repository, pull_request, log)
    logger.debug("draft: marking pull request #%d ready", pull_request.number)
    _set_draft(github, slug, pull_request, log, False)
    return True


def _changes_requested(reviews: tuple[Comment, ...]) -> bool:
    """Whether a reviewer's latest decision on the pull request asks for changes.

    As on GitHub, a review that only comments leaves the reviewer's earlier
    decision standing, and a later approval or dismissal replaces it.
    """
    decisions = {
        review.author: review.state for review in reviews if review.state != "COMMENTED"
    }
    return "CHANGES_REQUESTED" in decisions.values()


def _left_to_a_person(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest,
    plan: str,
) -> str | None:
    """Say why the pull request is left to a person, or None when it is not."""
    try:
        base_commit = github.latest_commit(slug, repository.base_branch())
        base_checks = github.checks(slug, base_commit)
    except GitError:
        return "the base branch's checks cannot be read"
    if any(check.failed and not is_skipped_check(check.name) for check in base_checks):
        return "the base branch's latest commit has failed checks"
    if auto_merge() != YOLO and for_a_person(plan) is not None:
        return "the plan leaves work to a person"
    if amended(plan):
        return "a comment amended the plan's acceptance criteria"
    if repository.has_foreign_commit(pull_request.head_commit):
        return "the head holds a commit Wonka did not write"
    if _changes_requested(github.reviews(slug, pull_request.number)):
        return "a review requests changes"
    return None


def status_note(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest,
    log: IssueLog,
    plan: str,
) -> list[str]:
    """Say what keeps the pull request a draft or unmerged, one fact a line.

    Replies read it to answer questions about the pull request's state, so
    each line states only what Wonka's own rules decide.
    """
    lines: list[str] = []
    mode = draft_mode()
    if mode == "always":
        lines.append('Wonka keeps it a draft, as `draft = "always"` says.')
    elif mode == "until-green" and log.data.get("draft_state") == "manual":
        lines.append(
            "A person changed its draft state, so Wonka no longer marks it "
            "ready or merges it; a person does."
        )
    elif mode == "until-green":
        lines.append(
            "It stays a draft until every check on its latest commit passes; "
            "Wonka then marks it ready for review."
        )
    if is_open(log):
        lines.append("It also waits for a person to pass Wonka's read check.")
    if auto_merge() == "never":
        lines.append('Wonka does not merge it, as `auto_merge = "never"` says.')
    elif reason := _left_to_a_person(github, repository, slug, pull_request, plan):
        lines.append(f"Wonka will not merge it itself: {reason}.")
    return lines


def measure(
    github: GitHub, slug: str, pull_request: PullRequest | None, log: IssueLog
) -> str | None:
    """Return the size the pull request's change measures, tests left out.

    GitHub's file list is read once per head commit, and the size is kept in
    the log, where the issue's size label reads it. A list GitHub does not
    give yields None, so a later call reads it again.
    """
    if pull_request is None or not pull_request.head_commit:
        return None
    recorded = log.data.get("measured")
    if recorded and recorded["commit"] == pull_request.head_commit:
        return recorded["size"]
    try:
        files = github.pull_request_files(slug, pull_request.number)
    except GitError as error:
        logger.debug("measure: the pull request's files cannot be read: %s", error)
        return None
    size = measured_size(files)
    log.set(measured={"commit": pull_request.head_commit, "size": size})
    return size


def _has_merge_queue(github: GitHub, repository: Repository, slug: str) -> bool:
    """Whether the base branch merges through a queue; unknown counts as no.

    A host that cannot say, such as an older GitHub Enterprise Server, gets
    the direct merge, which GitHub refuses if a queue is required after all.
    """
    try:
        return github.has_merge_queue(slug, repository.base_branch())
    except GitError as error:
        logger.debug("merge: whether the base has a merge queue is unknown: %s", error)
        return False


def merge(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    passed: bool,
    plan: str,
) -> Literal["merged", "queued"] | None:
    """Merge Wonka's own small, green pull request, when the policy allows.

    Only a ready pull request whose draft state Wonka still manages is merged,
    and only when the size its change measures is within `[github]`
    `auto_merge`, its read check, if on, passed, and nothing leaves it to a
    person. A base branch with a merge queue gets it added to the queue, which
    merges it with its own method, as `enqueue` says; any other is
    squash-merged at the head whose checks passed. A refusal is recorded,
    ends the command successfully, and is not retried. Returns `merged` or
    `queued`, or None when it did neither.
    """
    policy = auto_merge()
    if (
        pull_request is None
        or pull_request.draft
        or not pull_request.head_commit
        or not passed
        or policy == "never"
        or log.data.get("merge_refused")
        or is_open(log)
        or not _managed(log, pull_request)
    ):
        return None
    size = measure(github, slug, pull_request, log)
    if policy != YOLO and (size is None or SIZES.index(size) > SIZES.index(policy)):
        logger.debug("merge: the change measures %s, larger than auto_merge", size)
        return None
    reason = _left_to_a_person(github, repository, slug, pull_request, plan)
    if reason:
        logger.debug("merge: %s", reason)
        return None
    if _has_merge_queue(github, repository, slug):
        return "queued" if enqueue(github, slug, pull_request, log) else None
    profile = merged_profile(github.pull_request_files(slug, pull_request.number))
    try:
        github.merge_pull_request(
            slug, pull_request.number, pull_request.title, pull_request.head_commit
        )
    except GitError as error:
        logger.debug("merge: GitHub refused it: %s", error)
        log.set(merge_refused=True)
        return None
    logger.debug("merge: merged pull request #%d", pull_request.number)
    log.set(status="merged", merged=profile)
    return "merged"

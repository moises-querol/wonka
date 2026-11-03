"""Whether the issue's pull request is a draft: one until its work is green."""

from __future__ import annotations

import logging
import threading
from pathlib import PurePosixPath
from typing import Literal

from wonka.git import Comment, GitError, GitHub, PullRequest, Repository
from wonka.plan.sections import SIZES, amended, category, for_a_person
from wonka.profiles import fits_size, merged_profile
from wonka.settings import auto_merge, draft_mode, is_skipped_check, squash_on_ready
from wonka.tools import WORKFLOWS
from wonka.workspace import IssueLog, MergedProfile, last_review, last_tests

logger = logging.getLogger(__name__)
# What a merge attempt did: merge the pull request, find its base or branch
# moved under it, or attempt nothing.
MergeOutcome = Literal["merged", "moved", "none"]
# Files that decide what a test run runs, so a change to one of them by either
# side makes a green run of the branch's own files say nothing any more.
_LOCK_FILES = frozenset(
    {
        "Cargo.lock",
        "Gemfile.lock",
        "Pipfile.lock",
        "composer.lock",
        "go.sum",
        "package-lock.json",
        "pnpm-lock.yaml",
        "poetry.lock",
        "uv.lock",
        "yarn.lock",
    }
)
_MERGE_LOCKS: dict[str, threading.Lock] = {}
_CREATING_LOCK = threading.Lock()


def merge_lock(slug: str) -> threading.Lock:
    """Return the lock that lets one merge at a time into the repository `slug`.

    Every worker thread of one process shares it, so two issues that change
    one repository never merge at once.
    """
    with _CREATING_LOCK:
        return _MERGE_LOCKS.setdefault(slug, threading.Lock())


def _decides_tests(path: str) -> bool:
    """Whether a change to a path can change what the tests themselves run."""
    parts = PurePosixPath(path).parts
    return path.rsplit("/", 1)[-1] in _LOCK_FILES or parts[:2] == WORKFLOWS


def needs_retest(repository: Repository, head: str) -> bool:
    """Whether work that was green on `head` must be tested again before merging.

    It must when the base branch changed a file the branch also changed since
    they parted, so the green run saw neither side of it, and when either side
    changed a lock file or a workflow, which decides what the tests run.
    """
    branch = repository.branch_files(head)
    base = repository.base_files_since(head)
    return not set(branch).isdisjoint(base) or any(
        map(_decides_tests, (*branch, *base))
    )


def _managed(log: IssueLog, pull_request: PullRequest) -> bool:
    """Whether Wonka still decides if the pull request is a draft.

    It does with `draft = "until-green"`, until a person changes the state
    Wonka last set; from then on the state is theirs.
    """
    if draft_mode() != "until-green":
        return False
    state = log.data.get("draft_state", "draft" if pull_request.draft else "ready")
    if state == "manual":
        return False
    if (state == "draft") != pull_request.draft:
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


def hold(
    github: GitHub, slug: str, pull_request: PullRequest | None, log: IssueLog
) -> None:
    """Turn a pull request back into a draft while a run works on it again."""
    if pull_request is None or pull_request.draft or not _managed(log, pull_request):
        return
    logger.debug("draft: turning pull request #%d into a draft", pull_request.number)
    github.set_draft(slug, pull_request, True)
    log.set(draft_state="draft")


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

    Work that stalled unfinished stays a draft until a later run finishes it.
    Returns whether it was marked ready.
    """
    if (
        pull_request is None
        or not pull_request.draft
        or not passed
        or log.data["runs"][-1]["outcome"] != "published"
        or not _managed(log, pull_request)
    ):
        return False
    _squash(repository, pull_request, log)
    logger.debug("draft: marking pull request #%d ready", pull_request.number)
    github.set_draft(slug, pull_request, False)
    log.set(draft_state="ready")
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
    yolo: bool = False,
) -> str | None:
    """Say why the pull request is left to a person, or None when it is not.

    Work the plan leaves to a person is one of those reasons, unless `yolo`
    takes it on.
    """
    try:
        base_commit = github.latest_commit(slug, repository.base_branch())
        base_checks = github.checks(slug, base_commit)
    except GitError:
        return "the base branch's checks cannot be read"
    if any(check.failed and not is_skipped_check(check.name) for check in base_checks):
        return "the base branch's latest commit has failed checks"
    if not yolo and for_a_person(plan) is not None:
        return "the plan leaves work to a person"
    if amended(plan):
        return "a comment amended the plan's acceptance criteria"
    if repository.has_foreign_commit(pull_request.head_commit):
        return "the head holds a commit Wonka did not write"
    if _changes_requested(github.reviews(slug, pull_request.number)):
        return "a review requests changes"
    return None


def mergeable(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    plan: str,
    yolo: bool = False,
) -> str | None:
    """Say why Wonka leaves a green pull request open, or None when it may merge.

    A draft is no reason: once its checks pass, Wonka marks its own drafts
    ready. Everything else here needs a person, and none of it is about the
    plan's size or the work it leaves to one, which `yolo` ignores.
    """
    if pull_request is None or not pull_request.head_commit:
        return "there is no pull request to merge"
    if not _managed(log, pull_request):
        return "a person decides whether it is a draft"
    return _left_to_a_person(github, repository, slug, pull_request, plan, yolo)


def _policy_profile(
    github: GitHub, slug: str, pull_request: PullRequest, plan: str
) -> MergedProfile | None:
    """Return the profile of a pull request `[github]` `auto_merge` lets merge.

    None when the plan's size is not one Wonka merges, or when GitHub reports
    a change larger than that size.
    """
    size = category(plan).get("size")
    if size is None or SIZES.index(size) > SIZES.index(auto_merge()):
        logger.debug("merge: the plan's size is not one Wonka merges")
        return None
    profile = merged_profile(github.pull_request_files(slug, pull_request.number))
    if not fits_size(profile, size):
        logger.debug("merge: the change is larger than its plan size")
        return None
    return profile


def merge(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    passed: bool,
    plan: str,
    yolo: bool = False,
) -> MergeOutcome:
    """Squash-merge Wonka's own green pull request, when the policy allows.

    Only a ready pull request whose draft state Wonka still manages is merged,
    and only when nothing about it needs a person, as `mergeable` says. Without
    `yolo`, the plan's size must be within `[github]` `auto_merge` and the
    measured change must fit that size; with it, a green pull request is merged
    whatever its plan says. The merge is of the head whose checks passed, and
    only one merge at a time goes into a repository.

    A refusal is recorded, ends the command successfully, and is not retried.
    With `yolo` it is not recorded, since the base or the branch moved and the
    caller retries the merge once it brought the branch up to date.
    """
    policy = auto_merge()
    if (
        pull_request is None
        or pull_request.draft
        or not pull_request.head_commit
        or not passed
        or log.data.get("merge_refused")
        or (policy == "never" and not yolo)
    ):
        return "none"
    reason = mergeable(github, repository, slug, pull_request, log, plan, yolo)
    if reason is not None:
        logger.debug("merge: %s", reason)
        return "none"
    if yolo:
        profile = merged_profile(github.pull_request_files(slug, pull_request.number))
    else:
        profile = _policy_profile(github, slug, pull_request, plan)
        if profile is None:
            return "none"
    with merge_lock(slug):
        try:
            github.merge_pull_request(
                slug, pull_request.number, pull_request.title, pull_request.head_commit
            )
        except GitError as error:
            logger.debug("merge: GitHub refused it: %s", error)
            if yolo:
                return "moved"
            log.set(merge_refused=True)
            return "none"
    logger.debug("merge: merged pull request #%d", pull_request.number)
    log.set(status="merged", merged=profile)
    return "merged"

"""Whether the issue's pull request is a draft: one until its work is green."""

from __future__ import annotations

import logging

from wonka.config import AutoMerge
from wonka.git import GitError, GitHub, PullRequest, Repository
from wonka.plan.sections import SIZES, category, for_a_person
from wonka.profiles import fits_size, merged_profile
from wonka.settings import auto_merge, draft_mode, squash_on_ready
from wonka.workspace import IssueLog, MergedProfile

logger = logging.getLogger(__name__)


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


def _allowed_size(plan: str, policy: AutoMerge) -> str | None:
    """Return the plan's size when `policy` covers merging work of that size.

    A plan that states no legible size yields None, and so does `L`, which has
    no upper bound for the measured change to fit.
    """
    size = category(plan).get("size")
    if size is None or SIZES.index(size) > SIZES.index(policy):
        return None
    return size


def _profile_if_allowed(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest,
    plan: str,
    size: str,
) -> MergedProfile | None:
    """The change's profile when nothing leaves the pull request to a person.

    Logs why it yields None: the plan leaves work to a person, someone else
    wrote a commit on the branch, a review requests changes, or the change is
    larger than its plan size allows.
    """
    if for_a_person(plan) is not None:
        logger.debug("merge: the plan leaves work to a person")
        return None
    if repository.has_foreign_commit():
        logger.debug("merge: someone else wrote a commit on the branch")
        return None
    reviews = github.reviews(slug, pull_request.number)
    if any(review.state == "CHANGES_REQUESTED" for review in reviews):
        logger.debug("merge: a review requests changes")
        return None
    profile = merged_profile(github.pull_request_files(slug, pull_request.number))
    if not fits_size(profile, size):
        logger.debug("merge: the change is larger than its plan size")
        return None
    return profile


def _squash_merge(
    github: GitHub,
    slug: str,
    pull_request: PullRequest,
    log: IssueLog,
    profile: MergedProfile,
) -> bool:
    """Merge the pull request, or record GitHub's refusal and leave it open.

    A refusal ends the command successfully and no later call retries it.
    Returns whether it merged.
    """
    try:
        github.merge_pull_request(slug, pull_request.number, pull_request.title)
    except GitError as error:
        logger.debug("merge: GitHub refused it: %s", error)
        log.set(merge_refused=True)
        return False
    logger.debug("merge: merged pull request #%d", pull_request.number)
    log.set(status="merged", merged=profile)
    return True


def merge(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    passed: bool,
    plan: str,
) -> bool:
    """Squash-merge Wonka's own small, green pull request, when the policy allows.

    Only a ready pull request whose draft state Wonka still manages is merged,
    and only when its plan's size is within `[github]` `auto_merge` and
    nothing leaves it to a person. Returns whether it merged.
    """
    policy = auto_merge()
    if (
        pull_request is None
        or pull_request.draft
        or not passed
        or policy == "never"
        or log.data.get("merge_refused")
    ):
        return False
    if not _managed(log, pull_request):
        return False
    size = _allowed_size(plan, policy)
    if size is None:
        logger.debug("merge: the plan's size is not one Wonka merges")
        return False
    profile = _profile_if_allowed(github, repository, slug, pull_request, plan, size)
    if profile is None:
        return False
    return _squash_merge(github, slug, pull_request, log, profile)

"""Whether the issue's pull request is a draft: one until its work is green."""

from __future__ import annotations

import logging

from wonka.git import GitHub, PullRequest
from wonka.settings import draft_mode
from wonka.workspace import IssueLog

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


def release(
    github: GitHub,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    passed: bool,
) -> bool:
    """Mark a draft ready for review once every check on Wonka's commit passed.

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
    logger.debug("draft: marking pull request #%d ready", pull_request.number)
    github.set_draft(slug, pull_request, False)
    log.set(draft_state="ready")
    return True

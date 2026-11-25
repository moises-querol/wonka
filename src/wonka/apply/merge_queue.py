"""Merging through the base branch's merge queue: joining it, waiting, coming back.

Joining the queue is not merging: the queue runs its checks on the pull request
merged into the latest base branch, and merges it later or takes it out again.
"""

from __future__ import annotations

import logging
import sys

from wonka.git import GitError, GitHub, PullRequest
from wonka.workspace.issue import IssueLog
from wonka.workspace.log import MergeQueueRecord

# How many times one head commit is queued before it is left to a person.
MAX_QUEUED = 2
# Removals whose cause a run fixes before the new commit is queued.
_FIXED_BY_A_RUN = {
    "merge_conflict": "it conflicts with the base branch",
    "failed_checks": "its checks failed merged into the base branch",
}
_REASONS = {**_FIXED_BY_A_RUN, "manual": "a person removed it"}
logger = logging.getLogger(__name__)


def _record(log: IssueLog) -> MergeQueueRecord:
    return log.data.get("merge_queue") or {
        "queued": False,
        "heads": [],
        "removals": [],
    }


def describe(reason: str) -> str:
    """Say in words why the queue removed a pull request, with GitHub's reason."""
    words = _REASONS.get(reason)
    return f"{words} ({reason})" if words else f"GitHub gives the reason {reason!r}"


def pending_fix(log: IssueLog) -> str | None:
    """Return the reason of a removal the next run is to fix, if one is pending."""
    return _record(log).get("fix")


def take_fix(log: IssueLog) -> str | None:
    """Hand a pending removal's reason to the run starting now, clearing it."""
    record = _record(log)
    reason = record.pop("fix", None)
    if reason is not None:
        log.set(merge_queue=record)
    return reason


def enqueue(
    github: GitHub, slug: str, pull_request: PullRequest, log: IssueLog
) -> bool:
    """Add the pull request to the merge queue; return whether it joined.

    One a person took out of the queue is theirs to queue, and a head commit
    already queued `MAX_QUEUED` times is not queued again. A refusal is
    printed with GitHub's message and recorded, like a refused merge.
    """
    record = _record(log)
    head = pull_request.head_commit
    if record.get("manual"):
        logger.debug("merge queue: a person removed it, so it is theirs to queue")
        return False
    if record["heads"].count(head) >= MAX_QUEUED:
        logger.debug("merge queue: %s was queued %d times", head[:7], MAX_QUEUED)
        return False
    try:
        github.enqueue_pull_request(slug, pull_request)
    except GitError as error:
        print(
            f"GitHub refused to add the pull request to the merge queue: {error}",
            file=sys.stderr,
        )
        log.set(merge_refused=True)
        return False
    log.set(merge_queue={**record, "queued": True, "heads": [*record["heads"], head]})
    return True


def waits_in_queue(github: GitHub, log: IssueLog) -> bool:
    """Whether the pull request Wonka queued still waits in the merge queue.

    While it waits, the call ends with nothing done. Once the queue removed
    it, the reason GitHub gives is printed and recorded: a conflict or failed
    checks become work for the next run, and any other cause lets this call
    queue the same head again. One a person removed, or turned into a draft,
    is left to them. A state that cannot be read ends the call, so a queued
    pull request is never worked on.
    """
    record = _record(log)
    pull_request = log.data.get("pull_request")
    if not record["queued"] or pull_request is None:
        return False
    try:
        state = github.merge_queue_state(log.code_slug, pull_request["number"])
    except GitError as error:
        print(f"Could not read the merge queue: {error}", file=sys.stderr)
        return True
    if state.queued:
        print(f"The pull request waits in the merge queue: {pull_request['url']}")
        return True
    record["queued"] = False
    head = record["heads"][-1] if record["heads"] else ""
    removal = state.removal
    if removal is None:
        print("The pull request left the merge queue without a reason from GitHub.")
    else:
        print(f"The merge queue removed the pull request: {describe(removal.reason)}.")
        record["removals"] = [
            *record["removals"],
            {"head": head, "reason": removal.reason},
        ]
    if state.draft or (removal and removal.by_person):
        record["manual"] = True
        print("A person took it out of the queue, so it is left to them.")
    elif removal and removal.reason in _FIXED_BY_A_RUN:
        record["fix"] = removal.reason
    elif record["heads"].count(head) >= MAX_QUEUED:
        print(
            f"Its head commit {head[:7]} was queued {MAX_QUEUED} times, so it is "
            "left to a person."
        )
    log.set(merge_queue=record)
    return False

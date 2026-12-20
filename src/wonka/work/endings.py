"""The pull requests that ended since `work` last saw them open.

Each pass compares the store's issues whose pull request has no recorded
ending with the open pull requests it lists anyway, and records the ending of
those no longer open. A merge GitHub closes the issue for leaves the labelled
issues `work` lists, so nothing else would notice it until `clean`.
"""

from __future__ import annotations

import logging
from contextlib import nullcontext
from itertools import groupby

from wonka.apply.ending import record_ending
from wonka.clean.retention import finish
from wonka.git import AppError, GitError, GitHub, UnavailableError
from wonka.output import about, print_error, print_issue
from wonka.settings import workspace_root
from wonka.store import IssueHeldError, RecordedPullRequest, Store
from wonka.work.in_review import InReview
from wonka.work.unchanged import UnchangedMessages
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import FINISHED

logger = logging.getLogger(__name__)
_FAILURES = (AppError, GitError, OSError, ValueError)


def record_endings(
    github: GitHub,
    store: Store,
    in_review: InReview,
    messages: UnchangedMessages | None = None,
) -> int:
    """Record the ending of each stored pull request no longer open; return
    how many repositories or issues failed, each printed.

    A repository is listed once, through `in_review`, so the pass reuses the
    listing; a pull request still open costs no other call. An issue another
    step holds is skipped: that step, or the next pass, records it. A listing
    GitHub was unavailable for is raised, since it would fail the whole pass.
    """
    failures = 0
    recorded = store.unfinished_pull_requests()
    by_repository = sorted(recorded, key=lambda found: found.slug)
    for slug, found in groupby(by_repository, key=lambda found: found.slug):
        try:
            still_open = in_review.open_in(slug)
        except UnavailableError:
            raise
        except _FAILURES as error:
            print_error(slug, error)
            failures += 1
            continue
        for pull_request in found:
            if pull_request.issue not in still_open:
                failures += _record(github, pull_request, messages)
    return failures


def _record(
    github: GitHub,
    pull_request: RecordedPullRequest,
    messages: UnchangedMessages | None,
) -> int:
    """Record one issue's ending under its hold; return 1 when it failed."""
    reference = pull_request.issue
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    try:
        with (
            workspace.store.hold(reference),
            about(reference),
            messages.on(f"ending of {reference.url}") if messages else nullcontext(),
        ):
            # Read again under the hold: a step may have recorded it meanwhile.
            data = workspace.read_log()
            recorded = data and data.get("pull_request")
            if not data or not recorded or data.get("status") in FINISHED:
                return 0
            print_issue(reference)
            log = IssueLog(workspace, data, progress=False)
            ending = record_ending(github, workspace, log)
            url = recorded["url"]
            print(f"Pull request {ending or 'ended, left to record later'}: {url}")
            if ending in FINISHED:
                finish(workspace)
    except IssueHeldError:
        logger.debug("endings: %s is held; a later pass records it", reference.url)
    except _FAILURES as error:
        print_error(reference, error)
        return 1
    return 0

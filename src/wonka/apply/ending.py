"""How an issue's pull request ended, recorded once for every command that sees it.

`apply`, `work`, and `clean` all record an ending here, under the issue's
hold. It imports no model SDK, so `clean` loads none until a merged issue is
left to learn from.
"""

from __future__ import annotations

import logging
from typing import Literal

from wonka.apply.history import finished_rows
from wonka.clean import retention
from wonka.git import AppError, Forge, GitError
from wonka.output import print_warning
from wonka.profiles import read_merged_profile
from wonka.workspace.issue import IssueLog, IssueWorkspace

logger = logging.getLogger(__name__)

Ending = Literal["open", "merged", "closed"]


def record_ending(
    github: Forge, workspace: IssueWorkspace, log: IssueLog
) -> Ending | None:
    """Record how the issue's recorded pull request ended, and return it.

    A merge is recorded with its merged profile, once its unfinished work is
    learned from, or not at all: None says a read or a lesson failed and a
    later call tries again. An ending already recorded is not recorded again;
    a closed pull request is read again, since a person may reopen it, which
    returns the issue to `pr_open`. A recorded merge only closes the issue,
    if that is left. The history rows are written as the ending is recorded.
    Raises `AppError` or `GitError` when the state cannot be read, and
    `ValueError` naming the issue when its log records no pull request.
    """
    recorded = log.data.get("pull_request")
    if not recorded:
        raise ValueError(f"{workspace.issue.url} records no pull request.")
    status = log.data.get("status")
    if status == "merged":
        retention.learn_merged(workspace, log, github.terms)
        record_merge(github, workspace, log)
        return "merged"
    state = github.pull_request_state(log.code_slug, recorded["number"])
    if state == "open":
        if status == "closed":
            log.set(status="pr_open", history_recorded=False)
        return "open"
    if state == "closed":
        if status != "closed":
            log.set(status="closed")
        _record_history(github, workspace, log)
        return "closed"
    profile = read_merged_profile(
        github, log.code_slug, recorded["number"], workspace.root
    )
    if profile is None or not retention.learn_merged(workspace, log, github.terms):
        return None
    log.set(status="merged", merged=profile)
    record_merge(github, workspace, log)
    return "merged"


def record_merge(github: Forge, workspace: IssueWorkspace, log: IssueLog) -> None:
    """Finish a merge the log records: write its history rows, close the issue."""
    _record_history(github, workspace, log)
    close_issue(github, workspace, log)


def close_issue(github: Forge, workspace: IssueWorkspace, log: IssueLog) -> None:
    """Close the issue a merged pull request finished, if it is still open.

    GitHub closes it from the pull request's closing keyword, but not always.
    The issue is looked up once per merge, so one a person reopens stays open.
    A failed read or close is printed and tried again by a later call.
    """
    if log.data.get("issue_closed"):
        return
    issue = workspace.issue
    try:
        if github.issue_details(issue).open:
            github.close_issue(issue.slug, issue.number)
            print(f"Closed the issue, which the merge left open: {issue.url}")
    except GitError as error:
        print_warning(f"Could not close the issue {issue.url}: {error}")
        return
    log.set(issue_closed=True)


def _record_history(github: Forge, workspace: IssueWorkspace, log: IssueLog) -> None:
    """Write the issue's history rows, one per model, from its ended log.

    A failure is logged only: it never undoes the ending, and a later call
    writes them, as the log says they are not yet. Rows are upserted on
    repository, number, and model, so a reopened pull request's are replaced.
    """
    if log.data.get("history_recorded"):
        return
    reference = workspace.issue
    try:
        rows = finished_rows(
            github, reference, log.data, workspace.store.plan(reference)
        )
        workspace.store.add_history(rows)
    except (AppError, GitError, OSError, ValueError, KeyError, TypeError) as error:
        logger.warning(
            "Could not record the history of issue %s: %s", reference.url, error
        )
        return
    log.set(history_recorded=True)

"""`/wonka cancel` comments written while a run works on the issue.

The run only notices them, between rounds, and ends; `work` acts on the
command afterwards, as on any other, which is what holds the issue.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from wonka import bot
from wonka.git import Comment, GitHub, IssueReference, PullRequest, Trust
from wonka.workspace import IssueLog

logger = logging.getLogger(__name__)


class CancelledError(Exception):
    """A trusted `/wonka cancel` came while the run was working."""


def cancel_check(
    github: GitHub,
    reference: IssueReference,
    pull_request: PullRequest | None,
    log: IssueLog,
    trust: Trust,
) -> Callable[[], bool]:
    """Return a check for a cancel written since apply prepared to inspect comments.

    It reads the issue's conversation and, once there is one, the pull
    request's, whose comments are issue comments too of the repository the
    issue changes.
    """
    places = [reference]
    if pull_request is not None:
        owner, repository = log.code_slug.split("/")
        places.append(
            IssueReference(owner, repository, pull_request.number, reference.host)
        )

    def comments() -> list[Comment]:
        return [comment for place in places for comment in github.issue_comments(place)]

    # GitHub timestamps have second precision and need not match the host's
    # clock. Compare comment revisions instead, including edits to old comments.
    existing = {(c.kind, c.id, c.updated_at, c.body) for c in comments()}

    def cancelled() -> bool:
        handled = {
            (entry["kind"], entry["id"]) for entry in log.data.get("commands", [])
        }
        for comment in comments():
            if (
                is_cancel(comment, trust)
                and (comment.kind, comment.id) not in handled
                and (comment.kind, comment.id, comment.updated_at, comment.body)
                not in existing
            ):
                logger.info("cancel: /wonka cancel from %s", comment.author)
                return True
        return False

    return cancelled


def is_cancel(comment: Comment, trust: Trust) -> bool:
    """Only trusted conversation comments can cancel work."""
    return (
        comment.kind == "conversation"
        and bot.is_trusted_command(comment, trust)
        and bot.command_name(comment.body) == "cancel"
    )

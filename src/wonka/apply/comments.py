"""Review comments on the issue's pull request: which are new, which need work."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from langchain_core.language_models import BaseChatModel

from wonka import prompts
from wonka.agent import complete
from wonka.apply.coderabbit import expand_scenario_links
from wonka.bot import REPLY_MARKER, addressed_to_bots, is_command, mentions
from wonka.git import Comment, Forge, PullRequest, Terms, Trust
from wonka.models import ModelFactory
from wonka.providers import ModelSettings
from wonka.workspace.issue import IssueLog, record_times
from wonka.workspace.log import AddressedComment, ModelCall, new_model_call

logger = logging.getLogger(__name__)
_VERDICT = re.compile(r"^\s*(\d+)\s*[:.)-]\s*(act|skip)\b", re.IGNORECASE)


@dataclass(frozen=True)
class CommentCheck:
    """The new review comments, split by whether they ask for something."""

    actionable: list[Comment] = field(default_factory=list)
    skipped: list[Comment] = field(default_factory=list)
    model_calls: list[ModelCall] = field(default_factory=list)


def comments_text(comments: Sequence[Comment], quoted: bool = True) -> str:
    """Render review comments with their author and, when known, their place.

    With `quoted`, each comment is followed by those it was read with, under
    their own author, so a bot's words are never passed off as a person's.
    """
    pieces: list[str] = []
    for comment in comments:
        place: dict[str, str | int] = {}
        if comment.path:
            place["path"] = comment.path
        if comment.line:
            place["line"] = comment.line
        pieces.append(
            prompts.fence("comment", comment.body, author=comment.author, **place)
        )
        if quoted:
            pieces.extend(
                prompts.fence("comment", other.body, author=other.author)
                for other in comment.quoted
            )
    return "\n\n".join(pieces)


def new_comments(
    comments: Sequence[Comment],
    addressed: Sequence[AddressedComment],
    trust: Trust,
    bots: bool,
) -> list[Comment]:
    """Keep trusted review comments that were added or edited since last time.

    Without `bots`, bots' comments are left out, and so stay new. `/wonka`
    commands are never review comments, nor are comments for trusted bots
    alone, such as `@coderabbitai review`. A bot's edit does not make its
    comment new again, since review bots rewrite their summaries on each push.
    """
    seen = {(entry["kind"], entry["id"], entry["updated_at"]) for entry in addressed}
    seen_ids = {(entry["kind"], entry["id"]) for entry in addressed}
    return [
        comment
        for comment in comments
        if trust.trusts(comment)
        and (bots or not comment.bot)
        and REPLY_MARKER not in comment.body
        and not is_command(comment.body)
        and not addressed_to_bots(comment.body, trust.logins)
        and (comment.kind, comment.id, comment.updated_at) not in seen
        and not (comment.bot and (comment.kind, comment.id) in seen_ids)
    ]


def triage(
    model: BaseChatModel, comments: Sequence[Comment], terms: Terms | None = None
) -> tuple[list[Comment], list[Comment], dict[str, object]]:
    """Split comments into those that ask for something and those that do not.

    Returns the comments to act on, the comments to skip, and the token usage.
    A comment is skipped only when the model says so explicitly.
    """
    numbered = "\n\n".join(
        prompts.fence(
            "comment",
            "\n\n".join([comment.body, *(other.body for other in comment.quoted)]),
            number=number,
        )
        for number, comment in enumerate(comments, start=1)
    )
    text, usage = complete(
        model=model,
        system_prompt=prompts.load("triage.md", terms=terms),
        request=numbered,
    )
    skip = {
        int(match[1])
        for match in map(_VERDICT.match, text.splitlines())
        if match and match[2].lower() == "skip"
    }
    actionable: list[Comment] = []
    skipped: list[Comment] = []
    for number, comment in enumerate(comments, start=1):
        (skipped if number in skip else actionable).append(comment)
    return actionable, skipped, usage


def mark_checked(
    log: IssueLog,
    comments: Sequence[Comment],
    action: Literal["addressed", "skipped"],
) -> None:
    """Record in the log that comments were `addressed` or `skipped`."""
    entries: list[AddressedComment] = [
        {
            "kind": comment.kind,
            "id": comment.id,
            "updated_at": comment.updated_at,
            "action": action,
        }
        for comment in comments
    ]
    log.set(addressed_comments=[*log.data.get("addressed_comments", []), *entries])


def check_comments(
    *,
    github: Forge,
    model: ModelSettings,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    trust: Trust,
    bots: bool,
) -> CommentCheck:
    """Read the pull request's new comments and sort out those needing work.

    Comments that ask for nothing are checked off in the log at once. One
    that @mentions Wonka's account is never skipped, whatever triage says, so
    a person who asks Wonka something always gets a reply.
    """
    if pull_request is None:
        return CommentCheck()
    every = github.pull_request_comments(slug, pull_request.number)
    found = expand_scenario_links(
        new_comments(every, log.data.get("addressed_comments", []), trust, bots),
        every,
    )
    logger.debug(
        "comments: %d new on pull request #%d", len(found), pull_request.number
    )
    if not found:
        return CommentCheck()
    # No run exists yet to save the call into; the next one keeps it.
    call = new_model_call("triage", model)
    with record_times(call, lambda: None):
        actionable, skipped, call["usage"] = triage(
            ModelFactory.create(model), found, github.terms
        )
    name = github.account.name()
    addressed = [comment for comment in skipped if mentions(comment.body, name)]
    if addressed:
        skipped = [comment for comment in skipped if comment not in addressed]
        actionable = [comment for comment in found if comment not in skipped]
    logger.debug(
        "comments: %d ask for something, %d skipped", len(actionable), len(skipped)
    )
    mark_checked(log, skipped, "skipped")
    return CommentCheck(actionable, skipped, [call])

"""Answer the review comments a run addressed, and resolve their threads."""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial

from langchain_core.language_models import BaseChatModel

from wonka import bot, prompts
from wonka.agent import complete
from wonka.apply.issues import issue_list
from wonka.git import Comment, GitError, GitHub, PullRequest
from wonka.settings import resolve_threads
from wonka.workspace.log import RequestedIssue

logger = logging.getLogger(__name__)
_HEADER = re.compile(
    r"^\s*(\d+)\s*[:.)-]\s*(changed|declined)\b\W*(.*)$", re.IGNORECASE
)
# Said when the model gave a comment no reply of its own.
_FALLBACK = "Looked at this in the latest push; see the pull request's changes."


@dataclass(frozen=True)
class Reply:
    """What a run did about one comment, and what to tell its author."""

    comment: Comment
    changed: bool
    text: str


def _sections(text: str) -> dict[int, tuple[bool, str]]:
    """Read the answer's `<number>: changed|declined` sections."""
    sections: dict[int, tuple[bool, list[str]]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        header = _HEADER.match(line)
        if header:
            current = [header[3]] if header[3].strip() else []
            sections[int(header[1])] = (header[2].lower() == "changed", current)
        elif current is not None:
            current.append(line)
    return {
        number: (changed, "\n".join(lines).strip())
        for number, (changed, lines) in sections.items()
    }


def reply_texts(
    *,
    model: BaseChatModel,
    comments: Sequence[Comment],
    report: str,
    issues: Sequence[RequestedIssue] = (),
) -> tuple[list[Reply], dict[str, object]]:
    """Write a reply per comment just addressed, and say whether code changed.

    `issues` are the ones the run opened, so a reply can link the issue its
    comment asked for. A comment the answer leaves out counts as declined, so
    its thread stays open.
    """
    numbered = "\n\n".join(
        prompts.fence("comment", comment.body, number=number, author=comment.author)
        for number, comment in enumerate(comments, start=1)
    )
    pieces = [
        f"Review comments:\n{numbered}",
        "Summary of the changes made for them:\n" + prompts.fence("report", report),
    ]
    if issues:
        pieces.append(f"Issues opened in this run:\n{issue_list(issues)}")
    text, usage = complete(
        model=model,
        system_prompt=prompts.load("reply.md"),
        request="\n\n".join(pieces),
    )
    sections = _sections(text)
    replies: list[Reply] = []
    for number, comment in enumerate(comments, start=1):
        changed, reply = sections.get(number, (False, ""))
        replies.append(Reply(comment, changed, reply or _FALLBACK))
    return replies, usage


def answer(
    github: GitHub, slug: str, pull_request: PullRequest, replies: Sequence[Reply]
) -> None:
    """Reply in each file comment's thread, and once in the conversation.

    Then resolve the threads of comments acted on with a change, as far as
    `[github]` `resolve_threads` allows. A failure is printed and the next
    reply or thread goes on.
    """
    name = github.account.name()
    number = pull_request.number
    in_threads = [reply for reply in replies if reply.comment.kind == "review_comment"]
    for reply in in_threads:
        logger.debug("reply: in the thread of comment %d", reply.comment.id)
        bot.post(
            f"reply to comment {reply.comment.id}",
            partial(
                github.reply_in_thread,
                slug,
                number,
                reply.comment.in_reply_to or reply.comment.id,
                bot.signed_reply(reply.text, name),
            ),
        )
    rest = [reply.text for reply in replies if reply not in in_threads]
    if rest:
        logger.debug("reply: posting on pull request #%d", number)
        bot.post(
            f"reply on pull request #{number}",
            partial(
                github.add_comment,
                slug,
                number,
                bot.signed_reply("\n\n".join(rest), name),
            ),
        )
    _resolve(github, slug, number, [reply for reply in in_threads if reply.changed])


def _resolve(github: GitHub, slug: str, number: int, changed: list[Reply]) -> None:
    policy = resolve_threads()
    if policy == "never" or not changed:
        return
    try:
        threads = github.review_threads(slug, number)
    except GitError as error:
        print(f"Could not read the review threads: {error}", file=sys.stderr)
        return
    for reply in changed:
        thread = next(
            (thread for thread in threads if reply.comment.id in thread.comments), None
        )
        if thread is None or thread.resolved or not (policy == "always" or thread.bot):
            continue
        logger.debug("reply: resolving the thread of comment %d", reply.comment.id)
        bot.post(
            f"resolve the thread of comment {reply.comment.id}",
            partial(github.resolve_thread, slug, thread),
        )

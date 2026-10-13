"""Review comments on the issue's pull request: which are new, which need work."""

from __future__ import annotations

import re
from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel

from wonka import prompts
from wonka.agent import complete
from wonka.git import Comment

# Hidden in Wonka's replies so they are not read back as review comments.
REPLY_MARKER = "<!-- wonka -->"
_VERDICT = re.compile(r"^\s*(\d+)\s*[:.)-]\s*(act|skip)\b", re.IGNORECASE)


def checked(comment: Comment, action: str) -> dict[str, object]:
    """Record that a comment was looked at, and whether it led to work."""
    return {
        "kind": comment.kind,
        "id": comment.id,
        "updated_at": comment.updated_at,
        "action": action,
    }


def new_comments(
    comments: Sequence[Comment], addressed: Sequence[dict[str, object]]
) -> list[Comment]:
    """Keep trusted review comments that were added or edited since last time."""
    seen = {(entry["kind"], entry["id"], entry["updated_at"]) for entry in addressed}
    return [
        comment
        for comment in comments
        if comment.trusted
        and REPLY_MARKER not in comment.body
        and (comment.kind, comment.id, comment.updated_at) not in seen
    ]


def triage(
    model: BaseChatModel, comments: Sequence[Comment]
) -> tuple[list[Comment], list[Comment], dict[str, object]]:
    """Split comments into those that ask for something and those that do not.

    Returns the comments to act on, the comments to skip, and the token usage.
    A comment is skipped only when the model says so explicitly.
    """
    numbered = "\n\n".join(
        f"Comment {number}:\n{comment.body}"
        for number, comment in enumerate(comments, start=1)
    )
    text, usage = complete(
        model=model, system_prompt=prompts.load("triage.md"), request=numbered
    )
    skipped_numbers = {
        int(match[1])
        for match in map(_VERDICT.match, text.splitlines())
        if match and match[2].lower() == "skip"
    }
    actionable = [
        comment
        for number, comment in enumerate(comments, start=1)
        if number not in skipped_numbers
    ]
    skipped = [
        comment
        for number, comment in enumerate(comments, start=1)
        if number in skipped_numbers
    ]
    return actionable, skipped, usage

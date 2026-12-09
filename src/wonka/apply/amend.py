"""Amend a plan's acceptance criteria when a person's comment overrules them."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from wonka import bot, prompts
from wonka.agent import complete
from wonka.apply.comments import comments_text
from wonka.git import Comment, GitHub, PullRequest, Trust
from wonka.models import ModelFactory
from wonka.plan.sections import acceptance_criteria, with_amended_criteria
from wonka.providers import ModelSettings
from wonka.workspace.issue import record_times
from wonka.workspace.log import ModelCall, new_model_call

logger = logging.getLogger(__name__)
_NUMBERED = re.compile(
    r"^\s*(waive|reword|refuse)\s+(\d+)\s*:\s*(\S.*)$", re.IGNORECASE
)
_ADDED = re.compile(r"^\s*add\s*:\s*(\S.*)$", re.IGNORECASE)
MAX_ADDED = 3
MAX_TEXT_CHARS = 300


@dataclass(frozen=True)
class Changes:
    """What a model's answer changes: by criterion number, and what it adds.

    A kept criterion concerns security, so a `refuse` line keeps it as it is,
    whatever a comment asks; `kept` holds why it stays.
    """

    waived: dict[int, str]
    reworded: dict[int, str]
    added: list[str]
    kept: dict[int, str]


def _changes(answer: str, count: int) -> Changes:
    """Read an answer's lines; a line of no known form or number is left out.

    A criterion is changed once, by the first line that names it, and a line
    that refuses to change it wins over any line that changes it.
    """
    changed: dict[int, tuple[str, str]] = {}
    kept: dict[int, str] = {}
    added: list[str] = []
    for line in answer.splitlines():
        if numbered := _NUMBERED.match(line):
            number = int(numbered[2])
            if not 1 <= number <= count:
                continue
            verb, text = numbered[1].lower(), numbered[3].strip()[:MAX_TEXT_CHARS]
            if verb == "refuse":
                kept.setdefault(number, text)
            else:
                changed.setdefault(number, (verb, text))
        elif add := _ADDED.match(line):
            added.append(add[1].strip()[:MAX_TEXT_CHARS])
    waived = {n: text for n, (verb, text) in changed.items() if verb == "waive"}
    reworded = {n: text for n, (verb, text) in changed.items() if verb == "reword"}
    for number in kept:
        waived.pop(number, None)
        reworded.pop(number, None)
    return Changes(waived, reworded, added, kept)


def _too_large(changes: Changes, count: int) -> bool:
    """Whether the changes make it different work, which needs a new plan.

    Waived criteria count, not reworded ones, since part of those still applies.
    """
    remaining = count - len(changes.waived) + len(changes.added)
    return (
        len(changes.waived) > max(1, count // 2)
        or len(changes.added) > MAX_ADDED
        or remaining == 0
    )


def _kept_note(criteria: Sequence[str], changes: Changes) -> str:
    """Say which criteria stay for security and why, or nothing if none do."""
    if not changes.kept:
        return ""
    listing = "\n".join(
        f"- {criteria[number - 1]} Reason: {why}"
        for number, why in sorted(changes.kept.items())
    )
    return f"These criteria stay, since they concern security:\n\n{listing}"


def _post(github: GitHub, slug: str, number: int, *parts: str) -> None:
    """Post the non-empty parts on the pull request as one signed comment."""
    body = "\n\n".join(part for part in parts if part)
    name = github.account.name()
    bot.post(
        "post on the pull request",
        lambda: github.add_comment(slug, number, bot.signed_reply(body, name)),
    )


def _amended(
    plan: str, criteria: Sequence[str], changes: Changes, authors: str
) -> tuple[str, list[str]]:
    """Return the plan with the changes made, and the lines that record them."""
    kept: list[str] = []
    record: list[str] = []
    for number, criterion in enumerate(criteria, start=1):
        if number in changes.waived:
            record.append(
                f"Waived for {authors}: {criterion} Reason: {changes.waived[number]}"
            )
        elif number in changes.reworded:
            kept.append(changes.reworded[number])
            record.append(
                f"Reworded for {authors}: {criterion} Now: {changes.reworded[number]}"
            )
        else:
            kept.append(criterion)
    kept.extend(changes.added)
    record.extend(f"Added for {authors}: {text}" for text in changes.added)
    return with_amended_criteria(plan, kept, record), record


def amend_criteria(
    *,
    github: GitHub,
    model: ModelSettings,
    slug: str,
    pull_request: PullRequest | None,
    plan: str,
    comments: Sequence[Comment],
    trust: Trust,
) -> tuple[str, list[ModelCall]]:
    """Return the plan as the comments leave it, and the model call it took.

    Only comments of people whose role is trusted count, as for `/wonka`
    commands, since a trusted bot can be steered by anyone who mentions it. The
    changes are posted on the pull request; changes too large for an amendment
    are not made, and the pull request says so.
    """
    people = [
        comment
        for comment in comments
        if not comment.bot and comment.association in trust.associations
    ]
    criteria = acceptance_criteria(plan)
    if pull_request is None or not people or not criteria:
        return plan, []
    numbered = "\n".join(
        f"{number}. {text}" for number, text in enumerate(criteria, start=1)
    )
    request = f"{prompts.fence('plan', numbered)}\n\n{comments_text(people, False)}"
    call = new_model_call("amend", model)
    with record_times(call, lambda: None):
        answer, call["usage"] = complete(
            model=ModelFactory.create(model),
            system_prompt=prompts.load("amend.md"),
            request=request,
        )
    changes = _changes(answer, len(criteria))
    kept = _kept_note(criteria, changes)
    if not (changes.waived or changes.reworded or changes.added):
        if kept:
            _post(github, slug, pull_request.number, kept)
        return plan, [call]
    if _too_large(changes, len(criteria)):
        logger.info("plan: the comments change too much to amend its criteria")
        _post(
            github,
            slug,
            pull_request.number,
            "These comments would change too many of the plan's acceptance "
            "criteria, so they stay as they were. If the work has changed, "
            "comment `/wonka plan <guidance>` on the issue to plan it again.",
            kept,
        )
        return plan, [call]
    authors = ", ".join(sorted({comment.author for comment in people}))
    amended, record = _amended(plan, criteria, changes, authors)
    logger.info("plan: amended %d acceptance criteria", len(record))
    listing = "\n".join(f"- {line}" for line in record)
    _post(
        github,
        slug,
        pull_request.number,
        "The plan's acceptance criteria changed for these comments, so "
        f"Wonka will not merge this pull request itself:\n\n{listing}",
        kept,
    )
    return amended, [call]

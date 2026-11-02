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
from wonka.models import ModelFactory, ModelSettings
from wonka.plan.sections import acceptance_criteria, with_amended_criteria
from wonka.workspace import ModelCall, record_times

logger = logging.getLogger(__name__)
_NUMBERED = re.compile(r"^\s*(waive|reword)\s+(\d+)\s*:\s*(\S.*)$", re.IGNORECASE)
_ADDED = re.compile(r"^\s*add\s*:\s*(\S.*)$", re.IGNORECASE)
MAX_ADDED = 3
MAX_TEXT_CHARS = 300


@dataclass(frozen=True)
class Changes:
    """What a model's answer changes: by criterion number, and what it adds."""

    waived: dict[int, str]
    reworded: dict[int, str]
    added: list[str]


def _changes(answer: str, count: int) -> Changes:
    """Read an answer's lines; a line of no known form or number is left out.

    A criterion is changed once, by the first line that names it.
    """
    waived: dict[int, str] = {}
    reworded: dict[int, str] = {}
    added: list[str] = []
    for line in answer.splitlines():
        if numbered := _NUMBERED.match(line):
            number = int(numbered[2])
            text = numbered[3].strip()[:MAX_TEXT_CHARS]
            if not 1 <= number <= count or number in waived or number in reworded:
                continue
            (waived if numbered[1].lower() == "waive" else reworded)[number] = text
        elif add := _ADDED.match(line):
            added.append(add[1].strip()[:MAX_TEXT_CHARS])
    return Changes(waived, reworded, added)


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
    call: ModelCall = {
        "purpose": "amend",
        "model": model.label,
        "settings": model.logged,
        "usage": {},
    }
    with record_times(call, lambda: None):
        answer, call["usage"] = complete(
            model=ModelFactory.create(model),
            system_prompt=prompts.load("amend.md"),
            request=f"{prompts.fence('plan', numbered)}\n\n{comments_text(people)}",
        )
    changes = _changes(answer, len(criteria))
    if not (changes.waived or changes.reworded or changes.added):
        return plan, [call]
    name = github.account.name()
    if _too_large(changes, len(criteria)):
        logger.info("plan: the comments change too much to amend its criteria")
        bot.post(
            "post on the pull request",
            lambda: github.add_comment(
                slug,
                pull_request.number,
                bot.signed_reply(
                    "These comments would change too many of the plan's acceptance "
                    "criteria, so they stay as they were. If the work has changed, "
                    "comment `/wonka plan <guidance>` on the issue to plan it again.",
                    name,
                ),
            ),
        )
        return plan, [call]
    authors = ", ".join(sorted({comment.author for comment in people}))
    amended, record = _amended(plan, criteria, changes, authors)
    logger.info("plan: amended %d acceptance criteria", len(record))
    listing = "\n".join(f"- {line}" for line in record)
    bot.post(
        "post on the pull request",
        lambda: github.add_comment(
            slug,
            pull_request.number,
            bot.signed_reply(
                "The plan's acceptance criteria changed for these comments, so "
                f"Wonka will not merge this pull request itself:\n\n{listing}",
                name,
            ),
        ),
    )
    return amended, [call]

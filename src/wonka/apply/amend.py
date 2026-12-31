"""Amend a plan's acceptance criteria when a person's comment or issue edit
overrules them."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass

from wonka import bot, prompts
from wonka.agent import complete
from wonka.apply.comments import comments_text
from wonka.git import Comment, Forge, Issue, PullRequest, Trust
from wonka.models import ModelFactory
from wonka.plan.sections import acceptance_criteria, issue_hash, with_amended_criteria
from wonka.providers import ModelSettings
from wonka.workspace.issue import IssueLog, record_times
from wonka.workspace.log import ModelCall, new_model_call

logger = logging.getLogger(__name__)
_NUMBERED = re.compile(
    r"^\s*(waive|reword|drop|refuse)\s+(\d+)\s*:\s*(\S.*)$", re.IGNORECASE
)
_ADDED = re.compile(r"^\s*add\s*:\s*(\S.*)$", re.IGNORECASE)
MAX_ADDED = 3
MAX_TEXT_CHARS = 300


@dataclass(frozen=True)
class Changes:
    """What a model's answer changes: by criterion number, and what it adds.

    A kept criterion concerns security, so a `refuse` line keeps it as it is,
    whatever a comment asks; `kept` holds why it stays. A `dropped` one
    concerns security too, but the owner's edit to the issue removed the
    feature it covers.
    """

    waived: dict[int, str]
    reworded: dict[int, str]
    added: list[str]
    kept: dict[int, str]
    dropped: dict[int, str]


@dataclass(frozen=True)
class Amendment:
    """The plan as an amendment leaves it, and the model calls it took.

    `conflicts` holds the criteria it kept though the issue or a trusted
    comment contradicts them: refused ones, and all it would change when the
    change is too large to make.
    """

    plan: str
    calls: list[ModelCall]
    conflicts: list[str]


def _changes(answer: str, count: int, issue_edited: bool = False) -> Changes:
    """Read an answer's lines; a line of no known form or number is left out.

    A criterion is changed once, by the first line that names it, and a line
    that refuses to change it wins over any line that changes it. A `drop`
    line counts only when the request carried the edited issue, since a
    comment alone never removes a criterion about security.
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
            if verb == "drop" and not issue_edited:
                continue
            if verb == "refuse":
                kept.setdefault(number, text)
            else:
                changed.setdefault(number, (verb, text))
        elif add := _ADDED.match(line):
            added.append(add[1].strip()[:MAX_TEXT_CHARS])
    waived = {n: text for n, (verb, text) in changed.items() if verb == "waive"}
    reworded = {n: text for n, (verb, text) in changed.items() if verb == "reword"}
    dropped = {n: text for n, (verb, text) in changed.items() if verb == "drop"}
    for number in kept:
        waived.pop(number, None)
        reworded.pop(number, None)
        dropped.pop(number, None)
    return Changes(waived, reworded, added, kept, dropped)


def _changed(changes: Changes) -> set[int]:
    """The numbers of the criteria the changes waive, reword, or drop."""
    return {*changes.waived, *changes.reworded, *changes.dropped}


def _too_large(changes: Changes, count: int) -> bool:
    """Whether the changes make it different work, which needs a new plan.

    Waived and dropped criteria count, not reworded ones, since part of those
    still applies.
    """
    waived = len(changes.waived) + len(changes.dropped)
    remaining = count - waived + len(changes.added)
    return (
        waived > max(1, count // 2) or len(changes.added) > MAX_ADDED or remaining == 0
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


def _post(github: Forge, slug: str, number: int, *parts: str) -> None:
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
        elif number in changes.dropped:
            record.append(
                "Waived since the owner's edit to the issue removed the feature it "
                f"covers: {criterion} Reason: {changes.dropped[number]}"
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
    github: Forge,
    model: ModelSettings,
    slug: str,
    pull_request: PullRequest | None,
    plan: str,
    comments: Sequence[Comment],
    trust: Trust,
    issue_body: str | None = None,
) -> Amendment:
    """Return the plan as the comments and the edited issue leave it.

    Only comments of people whose role is trusted count, as for `/wonka`
    commands, since a trusted bot can be steered by anyone who mentions it.
    `issue_body` is the issue as its trusted owner edited it after the plan,
    or None when it did not change. The changes are posted on the pull
    request; changes too large for an amendment are not made, and the pull
    request says so.
    """
    people = [
        comment
        for comment in comments
        if not comment.bot and comment.association in trust.associations
    ]
    criteria = acceptance_criteria(plan)
    if pull_request is None or not (people or issue_body is not None) or not criteria:
        return Amendment(plan, [], [])
    numbered = "\n".join(
        f"{number}. {text}" for number, text in enumerate(criteria, start=1)
    )
    request = prompts.join(
        [
            prompts.fence("plan", numbered),
            (
                "The issue, as its owner edited it after the plan was written:\n"
                + prompts.fence("issue_body", issue_body)
                if issue_body is not None
                else ""
            ),
            comments_text(people, False) if people else "",
        ]
    )
    call = new_model_call("amend", model)
    with record_times(call, lambda: None):
        answer, call["usage"] = complete(
            model=ModelFactory.create(model),
            system_prompt=prompts.load("amend.md", terms=github.terms),
            request=request,
        )
    changes = _changes(answer, len(criteria), issue_body is not None)
    kept = _kept_note(criteria, changes)
    refused = [criteria[number - 1] for number in sorted(changes.kept)]
    if not (_changed(changes) or changes.added):
        if kept:
            _post(github, slug, pull_request.number, kept)
        return Amendment(plan, [call], refused)
    if _too_large(changes, len(criteria)):
        logger.info(
            "Kept the plan's acceptance criteria because the changes were too large"
        )
        _post(
            github,
            slug,
            pull_request.number,
            "These changes would change too many of the plan's acceptance "
            "criteria, so they stay as they were. If the work has changed, "
            "comment `/wonka plan <guidance>` on the issue to plan it again.",
            kept,
        )
        overruled = [criteria[number - 1] for number in sorted(_changed(changes))]
        return Amendment(plan, [call], [*refused, *overruled])
    sources = sorted({comment.author for comment in people})
    if issue_body is not None:
        sources.append("the edited issue")
    amended, record = _amended(plan, criteria, changes, ", ".join(sources))
    logger.info("Amended the plan's acceptance criteria (changes: %d)", len(record))
    listing = "\n".join(f"- {line}" for line in record)
    cause = (
        "the edited issue and these comments"
        if issue_body is not None and people
        else "the edited issue"
        if issue_body is not None
        else "these comments"
    )
    _post(
        github,
        slug,
        pull_request.number,
        f"The plan's acceptance criteria changed for {cause}, so "
        f"Wonka will not merge this pull request itself:\n\n{listing}",
        kept,
    )
    return Amendment(amended, [call], refused)


def _edited_body(log: IssueLog, issue: Issue | None, trust: Trust) -> str | None:
    """The issue's body when it changed since it was planned, or None.

    As for comments, only an author whose role is trusted counts: an issue
    another opened is never read again, since its author may edit it, and its
    edit is noted as seen.
    """
    if issue is None:
        return None
    current = issue_hash(issue.body)
    if "issue_sha256" not in log.data:
        # A plan made before Wonka kept the hash: the issue as it is now is
        # where its edits start, since the text it was planned from is gone.
        log.set(issue_sha256=current)
        return None
    if current == log.data["issue_sha256"]:
        return None
    if issue.association not in trust.associations:
        logger.info("Ignored the edit of the issue because its author is not trusted")
        log.set(issue_sha256=current)
        return None
    return issue.body


def amend_plan(
    *,
    github: Forge,
    log: IssueLog,
    model: ModelSettings,
    slug: str,
    pull_request: PullRequest | None,
    plan: str,
    comments: Sequence[Comment],
    trust: Trust,
    issue: Issue | None,
) -> tuple[str, list[ModelCall]]:
    """Amend the plan as `amend_criteria` does, with the issue's edit if any.

    The log keeps the issue's hash once the amendment read its edit, and the
    criteria the amendment kept against the issue or a comment, while the
    plan still has them.
    """
    edited = _edited_body(log, issue, trust)
    amendment = amend_criteria(
        github=github,
        model=model,
        slug=slug,
        pull_request=pull_request,
        plan=plan,
        comments=comments,
        trust=trust,
        issue_body=edited,
    )
    if edited is not None and pull_request is not None:
        log.set(issue_sha256=issue_hash(edited))
    earlier = log.data.get("criteria_conflicts", [])
    criteria = acceptance_criteria(amendment.plan)
    conflicts = [criterion for criterion in earlier if criterion in criteria]
    conflicts += [
        criterion for criterion in amendment.conflicts if criterion not in conflicts
    ]
    if conflicts != earlier:
        log.set(criteria_conflicts=conflicts)
    return amendment.plan, amendment.calls

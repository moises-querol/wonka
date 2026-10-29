"""The sections of a plan that Wonka reads: its refusal, criteria, and asks."""

from __future__ import annotations

import re

# The first line of a plan that refuses its issue instead of planning it.
REFUSED = "## Refused"
# The plan's heading for what only a person can do; a new pull request's
# description ends with its section.
FOR_A_PERSON = "## For a person"
_HEADING = re.compile(r"#{1,6}\s+(?P<title>.*?)\s*#*\s*")
# A list item, with an optional task-list checkbox before its text.
_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(?P<text>.*)")


def refusal(plan: str) -> str | None:
    """Return why the planning agent refused the issue, or None for a plan."""
    heading, _, reason = plan.strip().partition("\n")
    if heading.strip().lower() != REFUSED.lower():
        return None
    return reason.strip() or "The planning agent gave no reason."


def plan_section(plan: str, title: str) -> list[str] | None:
    """Return the lines under the plan's heading `title`, or None without one.

    The heading matches at any level and whatever its case; its section ends
    at the next heading.
    """
    lines = plan.splitlines()
    for start, line in enumerate(lines):
        heading = _HEADING.fullmatch(line)
        if heading and heading["title"].lower() == title.lower():
            end = start + 1
            while end < len(lines) and not _HEADING.fullmatch(lines[end]):
                end += 1
            return lines[start + 1 : end]
    return None


def acceptance_criteria(plan: str) -> list[str]:
    """Return the items listed under the plan's "Acceptance criteria" heading.

    A line that continues an item, indented below it, is part of that item.
    A plan without the section yields no criteria.
    """
    criteria: list[str] = []
    for line in plan_section(plan, "Acceptance criteria") or []:
        if not line.strip():
            continue
        if item := _ITEM.fullmatch(line):
            criteria.append(item["text"].strip())
        elif criteria and line[0].isspace():
            criteria[-1] = f"{criteria[-1]} {line.strip()}"
    return [criterion for criterion in criteria if criterion]


def for_a_person(text: str) -> str | None:
    """Return the `## For a person` section of a plan or description, or None.

    The section, heading included, runs to the next heading, without its
    trailing blank lines.
    """
    lines = plan_section(text, FOR_A_PERSON.removeprefix("## "))
    if lines is None:
        return None
    return "\n".join([FOR_A_PERSON, *lines]).strip()

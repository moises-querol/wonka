"""The sections of a plan that Wonka reads: its refusal, criteria, and asks."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import NotRequired, TypedDict

# The first line of a plan that refuses its issue instead of planning it.
REFUSED = "## Refused"
# The plan's heading for an issue that needs several pull requests: it lists
# the pieces to file instead of an implementation plan.
SPLIT = "## Split"
# The heading plans written before `## Split` used for the same outcome.
_TOO_LARGE = "Too large"
# The plan's heading naming the one repository an implementation plan
# changes, when the issue may change several.
REPOSITORY = "## Repository"
# The plan's heading for what only a person can do; a new pull request's
# description ends with its section, after Wonka's own notes.
FOR_A_PERSON = "## For a person"
# The plan's heading for an issue the repository already resolves: it shows
# the evidence instead of steps, and the issue is closed.
ALREADY_DONE = "## Already done"
# The plan's heading for the changes people's comments made to its criteria.
AMENDED = "## Amended criteria"
# The plan's heading for the kind and size of the change it plans.
CATEGORY = "## Category"
# The Conventional Commit types and the sizes a category line may name.
CATEGORIES = ("feat", "fix", "refactor", "docs", "test", "chore", "perf")
SIZES = ("S", "M", "L", "XL")
_HEADING = re.compile(r"(?P<level>#{1,6})\s+(?P<title>.*?)\s*#*\s*")
# A heading's title that numbers a step, as in `### 1. Add the parser`.
_NUMBERED = re.compile(r"\d+[.)]\s+(?P<text>.*)")
# A list item, with an optional task-list checkbox before its text.
_ITEM = re.compile(r"\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?(?P<text>.*)")
# A field line of a piece of a split, as in `Repository: acme/widgets`.
_FIELD = re.compile(
    r"\s*\**(?P<name>repository|scope|acceptance criteria|agreements|after)"
    r"\**\s*:\s*\**\s*(?P<text>.*)",
    re.IGNORECASE,
)
# A piece's title once Wonka filed it, as in `Add the setting (acme/tracker#43)`.
_FILED = re.compile(r"(?P<title>.*?)\s*\((?P<issue>[\w.-]+/[\w.-]+#\d+)\)")


def refusal(plan: str) -> str | None:
    """Return why the planning agent refused the issue, or None for a plan."""
    heading, _, reason = plan.strip().partition("\n")
    if heading.strip().lower() != REFUSED.lower():
        return None
    return reason.strip() or "The planning agent gave no reason."


def _section(lines: list[str], title: str) -> range | None:
    """Return the lines of the first section headed `title`, heading included.

    The heading matches at any level and whatever its case; its section ends
    at the next heading of its level or higher, so it keeps its subheadings.
    """
    for start, line in enumerate(lines):
        heading = _HEADING.fullmatch(line)
        if heading and heading["title"].lower() == title.lower():
            level = len(heading["level"])
            end = start + 1
            while end < len(lines):
                following = _HEADING.fullmatch(lines[end])
                if following and len(following["level"]) <= level:
                    break
                end += 1
            return range(start, end)
    return None


def plan_section(plan: str, title: str) -> list[str] | None:
    """Return the lines under the plan's heading `title`, or None without one."""
    lines = plan.splitlines()
    section = _section(lines, title)
    return None if section is None else lines[section.start + 1 : section.stop]


def split(plan: str) -> str | None:
    """Return the pieces a plan splits its issue into, as written, or None.

    A plan whose issue fits one pull request has no `## Split` section. A
    plan's `## Too large` section, written before `## Split`, counts as one.
    """
    for title in (SPLIT.removeprefix("## "), _TOO_LARGE):
        lines = plan_section(plan, title)
        if lines is not None:
            return "\n".join(lines).strip()
    return None


@dataclass(frozen=True)
class Piece:
    """One pull request of a split: where it goes, what it does, and its order.

    `agreements` are what it must agree on with the other pieces, and `after`
    the titles of the pieces that must merge first. `issue` is the
    `<owner>/<repo>#<number>` its heading names once Wonka filed it, and
    `text` the lines under its heading.
    """

    title: str
    repository: str
    scope: str
    criteria: tuple[str, ...]
    agreements: tuple[str, ...]
    after: tuple[str, ...]
    issue: str | None = None
    text: str = field(default="", compare=False)


def _plain_value(text: str) -> str:
    """Return a field's value without Markdown decoration around it."""
    return text.strip().strip("`*_ \t")


def _piece(heading: str, lines: list[str]) -> Piece:
    """Read one `### <title>` subsection of a split into a piece."""
    filed = _FILED.fullmatch(heading)
    title = filed["title"] if filed else heading
    fields: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in lines:
        found = _FIELD.fullmatch(line)
        if found:
            current = fields.setdefault(found["name"].lower(), [])
            if found["text"].strip():
                current.append(found["text"])
        elif current is not None:
            current.append(line)

    def listed(name: str) -> tuple[str, ...]:
        items = _items(fields.get(name, []))
        if not items:
            items = [" ".join(line.strip() for line in fields.get(name, []))]
        kept = [_plain_value(item) for item in items]
        return tuple(item for item in kept if item and item.lower() != "none")

    after = [
        part for entry in listed("after") for part in re.split(r"\s*[,;]\s*", entry)
    ]
    return Piece(
        title=title,
        repository=_plain_value(" ".join(fields.get("repository", []))),
        scope=" ".join(line.strip() for line in fields.get("scope", [])).strip(),
        criteria=listed("acceptance criteria"),
        agreements=listed("agreements"),
        after=tuple(_plain_value(part) for part in after if _plain_value(part)),
        issue=filed["issue"] if filed else None,
        text="\n".join(lines).strip(),
    )


def pieces(plan: str) -> list[Piece]:
    """Return the pieces of the plan's `## Split`, one per `###` subsection.

    A plan without the section, or one written as `## Too large`, has none.
    """
    lines = plan_section(plan, SPLIT.removeprefix("## ")) or []
    titles = _piece_headings(lines)
    if not titles:
        return []
    ends = [*list(titles)[1:], len(lines)]
    return [
        _piece(title, lines[start + 1 : end])
        for (start, title), end in zip(titles.items(), ends, strict=True)
        if title
    ]


def _piece_headings(lines: list[str]) -> dict[int, str]:
    """Return the title of each `###` heading among the lines, by line number."""
    return {
        number: heading["title"]
        for number, line in enumerate(lines)
        if (heading := _HEADING.fullmatch(line)) and len(heading["level"]) == 3
    }


def with_filed_piece(plan: str, title: str, issue: str) -> str:
    """Return the plan with the split's piece `title` named after its issue.

    Its heading becomes `### <title> (<owner>/<repo>#<number>)`, which is how
    the plan records that the piece was filed, so it is never filed twice.
    """
    lines = plan.splitlines()
    section = _section(lines, SPLIT.removeprefix("## "))
    if section is None:
        raise ValueError("The plan has no split to name an issue in.")
    for number, heading in _piece_headings(lines[section.start : section.stop]).items():
        if heading == title:
            lines[section.start + number] = f"### {title} ({issue})"
            return "\n".join(lines) + ("\n" if plan.endswith("\n") else "")
    raise ValueError(f"The plan's split has no unfiled piece {title!r}.")


def filed_pieces(plan: str) -> list[Piece]:
    """Return the pieces of the plan's split that Wonka filed as issues."""
    return [piece for piece in pieces(plan) if piece.issue]


def split_problems(plan: str, allowed: Sequence[str]) -> list[str]:
    """Return why the plan's `## Split` cannot be kept, or nothing.

    Each piece must name one of the `allowed` repositories and list its
    acceptance criteria. A plan without the section has no problems.
    """
    if plan_section(plan, SPLIT.removeprefix("## ")) is None:
        return []
    found = pieces(plan)
    if not found:
        return ["it has no `### <title>` piece"]
    problems: list[str] = []
    for piece in found:
        if piece.repository not in allowed:
            named = piece.repository or "no repository"
            problems.append(
                f"the piece {piece.title!r} names {named}, not one of "
                f"{', '.join(allowed)}"
            )
        if not piece.criteria:
            problems.append(f"the piece {piece.title!r} has no acceptance criteria")
        if piece.issue:
            problems.append(
                f"the piece {piece.title!r} names the issue {piece.issue}, which "
                "only Wonka does once it files the piece"
            )
    return problems


def plan_repository(plan: str) -> str | None:
    """Return the repository the plan's `## Repository` section names, or None."""
    for line in plan_section(plan, REPOSITORY.removeprefix("## ")) or []:
        if line.strip():
            return _plain_value(line)
    return None


def person_only(plan: str) -> str | None:
    """Return what a person must do for a plan that leaves Wonka nothing, or None.

    Such a plan has no `## Steps` section and lists the whole issue under
    `## For a person`, such as adding dependencies, which Wonka's agents cannot
    do. A plan with an empty `## Steps` is malformed instead.
    """
    lines = plan_section(plan, FOR_A_PERSON.removeprefix("## ")) or []
    if plan_section(plan, "Steps") is not None or not _items(lines):
        return None
    return "\n".join(lines).strip()


def already_done(plan: str) -> str | None:
    """Return what in the repository already resolves the issue, or None.

    Such a plan has no `## Steps` section and gives the evidence under
    `## Already done`. A plan with steps is carried out instead.
    """
    lines = plan_section(plan, ALREADY_DONE.removeprefix("## "))
    if lines is None or plan_section(plan, "Steps") is not None:
        return None
    return "\n".join(lines).strip() or None


def acceptance_criteria(plan: str) -> list[str]:
    """Return the items listed under the plan's "Acceptance criteria" heading.

    A plan without the section yields no criteria.
    """
    return _items(plan_section(plan, "Acceptance criteria") or [])


def amended(plan: str) -> bool:
    """Whether a person's comment changed the plan's acceptance criteria."""
    return plan_section(plan, AMENDED.removeprefix("## ")) is not None


def with_amended_criteria(
    plan: str, criteria: Sequence[str], record: Sequence[str]
) -> str:
    """Return the plan with these criteria, and the record of what changed them.

    The record joins any earlier one, so it stays after the plan is amended again.
    """
    lines = plan.splitlines()
    section = _section(lines, "Acceptance criteria")
    if section is None:
        raise ValueError("The plan has no acceptance criteria to amend.")
    lines[section.start + 1 : section.stop] = [
        "",
        *(f"- {criterion}" for criterion in criteria),
        "",
    ]
    entries = [f"- {line}" for line in record]
    earlier = _section(lines, AMENDED.removeprefix("## "))
    if earlier is None:
        return "\n".join([*lines, "", AMENDED, "", *entries]).strip() + "\n"
    lines[earlier.stop : earlier.stop] = entries
    return "\n".join(lines).strip() + "\n"


def steps(plan: str) -> list[str]:
    """Return the items listed under the plan's "Steps" heading.

    A plan without the section yields no steps, so its step count is the
    length of this list. Numbered subheadings, when the section has any, are
    its steps instead, each given by its title.
    """
    lines = plan_section(plan, "Steps") or []
    headings = filter(None, map(_HEADING.fullmatch, lines))
    numbered = filter(None, (_NUMBERED.fullmatch(h["title"]) for h in headings))
    return [step["text"] for step in numbered] or _items(lines)


def carried_out(plan: str) -> bool:
    """Whether the plan is one to implement.

    A plan that refuses its issue, splits it, leaves everything to a person,
    or finds it already done is never carried out.
    """
    kinds = (refusal, split, person_only, already_done)
    return all(read(plan) is None for read in kinds)


def missing_sections(plan: str) -> list[str]:
    """Return the sections an implementation plan needs and has nothing under.

    A plan that is never carried out has none to miss.
    """
    if not carried_out(plan):
        return []
    needed = {"Steps": steps(plan), "Acceptance criteria": acceptance_criteria(plan)}
    return [name for name, items in needed.items() if not items]


def _items(lines: list[str]) -> list[str]:
    """Return the list items of the lines, each with its continuations folded in.

    The first item sets the list's indentation. A line that starts an item at
    that indentation or less counts as one; a line indented deeper, a
    sub-bullet included, continues the item above it.
    """
    items: list[str] = []
    level = 0
    for line in lines:
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        item = _ITEM.fullmatch(line)
        if item and (not items or indent <= level):
            level = indent if not items else level
            items.append(item["text"].strip())
        elif items and indent > level:
            continued = item["text"].strip() if item else line.strip()
            if continued:
                items[-1] = f"{items[-1]} {continued}"
    return [item for item in items if item]


def _plain(half: str) -> str:
    """Return one half of a category line without its Markdown decoration."""
    return half.strip(" `\t*")


class Category(TypedDict):
    """The type and size the plan's `## Category` line states.

    A half the plan leaves out or states off-list is left out of the result.
    """

    type: NotRequired[str]
    size: NotRequired[str]


def category(plan: str) -> Category:
    """Return the type and size the plan's "Category" section states.

    The first non-empty line of the section reads as `type, size`, with
    backticks or bold around either half and either half in any case. A half
    missing from it or outside its list is left out and the other half is
    kept. A plan without the section, or without a readable line, yields no
    category.
    """
    for line in plan_section(plan, CATEGORY.removeprefix("## ")) or []:
        if not line.strip():
            continue
        type_half, _, size_half = line.strip().partition(",")
        found: Category = {}
        if (type_name := _plain(type_half).lower()) in CATEGORIES:
            found["type"] = type_name
        if (size_name := _plain(size_half).upper()) in SIZES:
            found["size"] = size_name
        return found
    return {}


def split_for_a_person(text: str) -> tuple[str, str | None]:
    """Split text into the rest and its `## For a person` section, or None.

    The section, heading included, runs to the next heading.
    """
    lines = text.splitlines()
    section = _section(lines, FOR_A_PERSON.removeprefix("## "))
    if section is None:
        return text.strip(), None
    rest = "\n".join(lines[: section.start] + lines[section.stop :])
    found = "\n".join(lines[section.start : section.stop])
    return rest.strip(), found.strip()


def for_a_person(text: str) -> str | None:
    """Return the `## For a person` section of a plan, or None without one."""
    return split_for_a_person(text)[1]

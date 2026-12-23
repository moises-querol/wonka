"""The sections of a plan that Wonka reads: its refusal, criteria, and asks."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import NotRequired, TypedDict

from wonka.plan.document import PlanDocument, PlanSection, parse_plan


def issue_hash(body: str) -> str:
    """Fingerprint an issue's body, so a later call can tell that it was edited."""
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# The first line of a plan that refuses its issue instead of planning it.
REFUSED = "## Refused"
# The plan's heading for an issue that needs several pull requests: it lists
# the pieces to file instead of an implementation plan.
SPLIT = "## Split"
# The plan's heading naming the one repository an implementation plan
# changes, when the issue may change several.
REPOSITORY = "## Repository"
# The plan's heading for what only a person can do; a new pull request's
# description ends with its section, after Wonka's own notes.
FOR_A_PERSON = "## For a person"
# The plan's heading for the packages it asks Wonka to add or update.
DEPENDENCIES = "## Dependencies"
# The plan's heading for an issue the repository already resolves: it shows
# the evidence instead of steps, and the issue is closed.
ALREADY_DONE = "## Already done"
# The plan's heading for the changes people's comments made to its criteria.
AMENDED = "## Amended criteria"
# The plan's heading for the kind and size of the change it plans.
CATEGORY = "## Category"
_SPLIT_TITLE = SPLIT.removeprefix("## ")
_AMENDED_TITLE = AMENDED.removeprefix("## ")
_CRITERIA_TITLE = "Acceptance criteria"
# The Conventional Commit types and the sizes a category line may name.
CATEGORIES = ("feat", "fix", "refactor", "docs", "test", "chore", "perf")
SIZES = ("S", "M", "L", "XL")
# The patterns below meet text of any length, so none has two neighbouring
# repeats that match the same character: those take quadratic time.
# A heading line within a section: a split's `###` piece, or a step's.
_HEADING = re.compile(r"(?P<level>#{1,6})\s(?P<rest>.*)")
_PIECE_LEVEL = 3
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
# This matches from the title's last opening bracket on.
_FILED = re.compile(r"\((?P<issue>[\w.-]+/[\w.-]+#\d+)\)")


def refusal(plan: str) -> str | None:
    """Return why the planning agent refused the issue, or None for a plan."""
    heading, _, reason = plan.strip().partition("\n")
    if heading.strip().lower() != REFUSED.lower():
        return None
    return reason.strip() or "The planning agent gave no reason."


def _document(plan: str) -> PlanDocument:
    """Return the plan's document, its lines broken where `str.splitlines` breaks them.

    Each line is given `parse_plan` with a line break, so a heading on the
    last line or after a carriage return still starts a section.
    """
    return parse_plan("".join(f"{line}\n" for line in plan.splitlines()))


def _find(document: PlanDocument, title: str) -> int | None:
    """Return the index of the document's first section headed `title`, or None.

    The title matches whatever its case, its surrounding whitespace, and any
    closing `#`s.
    """
    for index, section in enumerate(document.sections):
        if section.title.strip().rstrip("#").strip().lower() == title.lower():
            return index
    return None


def _lines(document: PlanDocument, title: str) -> list[str] | None:
    """Return the lines of the document's section headed `title`, or None."""
    index = _find(document, title)
    return None if index is None else document.sections[index].body.splitlines()


def _with_section(
    document: PlanDocument, index: int, section: PlanSection
) -> PlanDocument:
    """Return the document with its section at `index` replaced."""
    sections = list(document.sections)
    sections[index] = section
    return PlanDocument(document.preamble, tuple(sections))


def plan_section(plan: str, title: str) -> list[str] | None:
    """Return the lines under the plan's `## <title>` heading, or None without one.

    The section runs to the plan's next `##` heading, so it keeps its
    subheadings.
    """
    return _lines(_document(plan), title)


def split(plan: str) -> str | None:
    """Return the pieces a plan splits its issue into, as written, or None.

    A plan whose issue fits one pull request has no `## Split` section.
    """
    lines = _lines(_document(plan), _SPLIT_TITLE)
    return None if lines is None else "\n".join(lines).strip()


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


def _heading(line: str) -> tuple[int, str] | None:
    """Return a heading line's level and title, or None for another line.

    The title comes without surrounding whitespace and closing `#`s.
    """
    found = _HEADING.fullmatch(line)
    if found is None:
        return None
    return len(found["level"]), found["rest"].strip().rstrip("#").rstrip()


def _filed(heading: str) -> tuple[str, str | None]:
    """Return a piece's title, and the issue its heading names once filed."""
    title, bracket, reference = heading.rpartition("(")
    found = _FILED.fullmatch(bracket + reference)
    return (title.rstrip(), found["issue"]) if found else (heading, None)


def _piece(heading: str, lines: list[str]) -> Piece:
    """Read one `### <title>` subsection of a split into a piece."""
    title, issue = _filed(heading)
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

    after = [part for entry in listed("after") for part in re.split(r"[,;]", entry)]
    return Piece(
        title=title,
        repository=_plain_value(" ".join(fields.get("repository", []))),
        scope=" ".join(line.strip() for line in fields.get("scope", [])).strip(),
        criteria=listed("acceptance criteria"),
        agreements=listed("agreements"),
        after=tuple(_plain_value(part) for part in after if _plain_value(part)),
        issue=issue,
        text="\n".join(lines).strip(),
    )


def pieces(plan: str) -> list[Piece]:
    """Return the pieces of the plan's `## Split`, one per `###` subsection.

    A plan without the section has none.
    """
    return _pieces(plan_section(plan, _SPLIT_TITLE) or [])


def _pieces(lines: list[str]) -> list[Piece]:
    """Return the pieces of a split's lines, one per `###` subsection."""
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
        number: heading[1]
        for number, line in enumerate(lines)
        if (heading := _heading(line)) and heading[0] == _PIECE_LEVEL
    }


def with_filed_piece(plan: str, title: str, issue: str) -> str:
    """Return the plan with the split's piece `title` named after its issue.

    Its heading becomes `### <title> (<owner>/<repo>#<number>)`, which is how
    the plan records that the piece was filed, so it is never filed twice.
    """
    document = _document(plan)
    index = _find(document, _SPLIT_TITLE)
    if index is None:
        raise ValueError("The plan has no split to name an issue in.")
    section = document.sections[index]
    lines = section.body.splitlines()
    for number, heading in _piece_headings(lines).items():
        if heading == title:
            lines[number] = f"### {title} ({issue})"
            body = "".join(f"{line}\n" for line in lines)
            text = _with_section(
                document, index, PlanSection(section.title, body)
            ).render()
            return text if plan.endswith("\n") else text.removesuffix("\n")
    raise ValueError(f"The plan's split has no unfiled piece {title!r}.")


def filed_pieces(plan: str) -> list[Piece]:
    """Return the pieces of the plan's split that Wonka filed as issues."""
    return [piece for piece in pieces(plan) if piece.issue]


def split_problems(plan: str, allowed: Sequence[str]) -> list[str]:
    """Return why the plan's `## Split` cannot be kept, or nothing.

    Each piece must name one of the `allowed` repositories and list its
    acceptance criteria. A plan without the section has no problems.
    """
    lines = plan_section(plan, _SPLIT_TITLE)
    if lines is None:
        return []
    found = _pieces(lines)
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
    document = _document(plan)
    lines = _lines(document, FOR_A_PERSON.removeprefix("## ")) or []
    if _lines(document, "Steps") is not None or not _items(lines):
        return None
    return "\n".join(lines).strip()


def already_done(plan: str) -> str | None:
    """Return what in the repository already resolves the issue, or None.

    Such a plan has no `## Steps` section and gives the evidence under
    `## Already done`. A plan with steps is carried out instead.
    """
    document = _document(plan)
    lines = _lines(document, ALREADY_DONE.removeprefix("## "))
    if lines is None or _lines(document, "Steps") is not None:
        return None
    return "\n".join(lines).strip() or None


def acceptance_criteria(plan: str) -> list[str]:
    """Return the items listed under the plan's "Acceptance criteria" heading.

    A plan without the section yields no criteria.
    """
    return _items(plan_section(plan, _CRITERIA_TITLE) or [])


def amended(plan: str) -> bool:
    """Whether a person's comment changed the plan's acceptance criteria."""
    return plan_section(plan, _AMENDED_TITLE) is not None


def with_amended_criteria(
    plan: str, criteria: Sequence[str], record: Sequence[str]
) -> str:
    """Return the plan with these criteria, and the record of what changed them.

    The record joins any earlier one, so it stays after the plan is amended again.
    """
    document = _document(plan)
    index = _find(document, _CRITERIA_TITLE)
    if index is None:
        raise ValueError("The plan has no acceptance criteria to amend.")
    listed = "".join(f"- {criterion}\n" for criterion in criteria)
    section = PlanSection(document.sections[index].title, f"\n{listed}\n")
    document = _with_section(document, index, section)
    entries = "".join(f"- {line}\n" for line in record)
    earlier = _find(document, _AMENDED_TITLE)
    if earlier is None:
        *sections, last = document.sections
        document = PlanDocument(
            document.preamble,
            (
                *sections,
                PlanSection(last.title, f"{last.body}\n"),
                PlanSection(_AMENDED_TITLE, f"\n{entries}"),
            ),
        )
    else:
        section = document.sections[earlier]
        section = PlanSection(section.title, section.body + entries)
        document = _with_section(document, earlier, section)
    return document.render().strip() + "\n"


def steps(plan: str) -> list[str]:
    """Return the items listed under the plan's "Steps" heading.

    A plan without the section yields no steps, so its step count is the
    length of this list. Numbered subheadings, when the section has any, are
    its steps instead, each given by its title.
    """
    lines = plan_section(plan, "Steps") or []
    headings = filter(None, map(_heading, lines))
    numbered = filter(None, (_NUMBERED.fullmatch(title) for _, title in headings))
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
    """Split text into the rest and its `## For a person` section, or None."""
    return split_section(text, FOR_A_PERSON)


def split_section(text: str, heading: str) -> tuple[str, str | None]:
    """Split text into the rest and its section under `heading`, or None.

    The section, heading included, runs to the next heading.
    """
    document = _document(text)
    index = _find(document, heading.removeprefix("## "))
    if index is None:
        return text.strip(), None
    sections = document.sections
    rest = PlanDocument(document.preamble, sections[:index] + sections[index + 1 :])
    found = PlanDocument("", (sections[index],))
    return rest.render().strip(), found.render().strip()


def for_a_person(text: str) -> str | None:
    """Return the `## For a person` section of a plan, or None without one."""
    return split_for_a_person(text)[1]

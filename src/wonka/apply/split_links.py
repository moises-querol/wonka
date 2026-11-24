"""How the pull request of a split's piece names its parent and its siblings.

A piece Wonka filed as a sub-issue closes only itself. Its pull request says
which issue it is part of, never closing it, and lists the pull requests the
other pieces had when it was written, read from their logs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from wonka.git import IssueReference
from wonka.plan.sections import pieces
from wonka.settings import workspace_root
from wonka.targets import filed_piece, parent_plan, piece_issue
from wonka.workspace.issue import IssueWorkspace

SIBLINGS_NOTE = "The other pieces of this split already have these pull requests:"


@dataclass(frozen=True)
class Sibling:
    """Another piece of the split, as the pull request names it, and its own."""

    issue: str
    title: str
    pull_request: str


@dataclass(frozen=True)
class SplitLinks:
    """The parent of a piece, as its pull request names it, and its siblings.

    `forms` are every way the pull request could name the parent.
    """

    parent: str
    forms: tuple[str, ...]
    siblings: tuple[Sibling, ...]


def mention(issue: IssueReference, slug: str) -> str:
    """How a pull request of the repository `slug` names the issue."""
    return f"#{issue.number}" if issue.slug == slug else f"{issue.slug}#{issue.number}"


def split_links(issue: IssueReference, slug: str) -> SplitLinks | None:
    """Return the parent and siblings of the piece filed as `issue`, if it is one.

    `slug` is the repository its pull request goes to.
    """
    filed = filed_piece(issue)
    if filed is None:
        return None
    parent = filed.parent
    siblings: list[Sibling] = []
    for piece in pieces(parent_plan(parent)):
        other = piece_issue(piece, issue.host)
        if other is None or other == issue:
            continue
        try:
            log = IssueWorkspace.for_issue(workspace_root(), other).read_log()
        except (OSError, ValueError):
            log = None
        recorded = (log or {}).get("pull_request")
        if recorded:
            siblings.append(Sibling(mention(other, slug), piece.title, recorded["url"]))
    forms = {mention(parent, slug), f"{parent.slug}#{parent.number}", parent.url}
    return SplitLinks(mention(parent, slug), tuple(sorted(forms)), tuple(siblings))


def without_closing(body: str, links: SplitLinks) -> str:
    """Return the body with every closing keyword for the parent made `Part of`.

    Merging one piece must not close the issue every piece is part of.
    """
    for form in links.forms:
        body = re.sub(
            rf"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+{re.escape(form)}"
            r"(?![\w/#])",
            f"Part of {links.parent}",
            body,
            flags=re.IGNORECASE,
        )
    return body


def with_split_links(body: str, links: SplitLinks) -> str:
    """Return the body of a piece's pull request naming its parent and siblings.

    It never closes the parent, says `Part of <parent>` once, and lists the
    pull requests the other pieces have.
    """
    body = without_closing(body, links)
    if f"Part of {links.parent}" not in body:
        body = f"{body}\n\nPart of {links.parent}".strip()
    if links.siblings:
        listed = "\n".join(
            f"- {sibling.issue} {sibling.title}: {sibling.pull_request}"
            for sibling in links.siblings
        )
        body = f"{body}\n\n{SIBLINGS_NOTE}\n\n{listed}"
    return body

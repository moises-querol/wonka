"""A split plan's pieces, filed as sub-issues of the issue and followed there.

Wonka files each piece of a `## Split` as an issue of the parent's repository
and names it in the piece's heading in the parent's stored plan, which is all
it records: a piece named that way is never filed again. The sub-issues carry
no label; the parent's label covers them.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace

from wonka.git import GitError, GitHub, IssueReference, LabelledIssue
from wonka.plan.sections import Piece, filed_pieces, pieces, with_filed_piece
from wonka.settings import label, workspace_root
from wonka.targets import issue_name, parent_plan, piece_issue
from wonka.workspace.issue import IssueWorkspace

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SubIssue:
    """A piece of the split, and what GitHub and its log say of its issue.

    `reference` is None until the piece is filed, `open` is None while GitHub
    does not list it as a sub-issue, and `pull_request` is the URL of its
    pull request once it has one.
    """

    piece: Piece
    reference: IssueReference | None
    open: bool | None
    pull_request: str | None = None


def piece_body(piece: Piece, parent: IssueReference) -> str:
    """The body of the issue filed for a piece: its section, and its parent."""
    return f"{piece.text}\n\nPart of {issue_name(parent)}"


def file_pieces(
    github: GitHub, parent: IssueReference, workspace: IssueWorkspace
) -> list[SubIssue]:
    """File the split's pieces not filed yet and link them to the parent.

    Each new issue is named in the plan as soon as it exists, so a `work`
    that is interrupted files only the rest when it runs again. A piece is
    made a sub-issue last, after its blocked-by links, so one GitHub lists as
    a sub-issue never starts before the pieces it waits for. The store records
    each filed piece's parent as it is filed, which is how Wonka finds a
    piece's split, and again for every piece, in case an earlier `work`
    stopped between the two; forgetting the parent forgets the pieces too.
    Returns every piece with its sub-issue.
    """
    plan = workspace.store.plan(workspace.issue) or ""
    for piece in pieces(plan):
        if piece.issue:
            continue
        filed = github.create_issue(parent.slug, piece.title, piece_body(piece, parent))
        plan = with_filed_piece(plan, piece.title, issue_name(filed))
        workspace.store.save_plan(workspace.issue, plan)
        workspace.store.set_parent(filed, parent)
        print(f"Filed {filed.url} for the piece {piece.title!r}.")
    listed = github.sub_issues(parent)
    linked = {issue.reference for issue in listed}
    found = _filed(plan, github)
    for _, reference in found:
        workspace.store.set_parent(reference, parent)
    missing = [(piece, issue) for piece, issue in found if issue not in linked]
    ids: dict[IssueReference, int] = {}
    for piece, reference in missing:
        _link(github, parent, reference, piece, found, ids)
    return sub_issues(github, parent, plan, None if missing else listed)


def _filed(plan: str, github: GitHub) -> list[tuple[Piece, IssueReference]]:
    return [
        (piece, reference)
        for piece in filed_pieces(plan)
        if (reference := piece_issue(piece, github.host)) is not None
    ]


def _link(
    github: GitHub,
    parent: IssueReference,
    reference: IssueReference,
    piece: Piece,
    filed: Sequence[tuple[Piece, IssueReference]],
    ids: dict[IssueReference, int],
) -> None:
    """Mark the piece blocked by those it comes after, then make it a sub-issue.

    `After:` names pieces by title; a name that is no piece of the split
    blocks nothing. A link already there is not added again. `ids` holds the
    issue ids already looked up, so each is asked of GitHub once.
    """

    def issue_id(issue: IssueReference) -> int:
        if issue not in ids:
            ids[issue] = github.issue_id(issue)
        return ids[issue]

    by_title = {other.title: issue for other, issue in filed}
    blockers = [by_title[title] for title in piece.after if title in by_title]
    if blockers:
        present = {issue.reference for issue in github.blocked_by(reference)}
        for blocker in blockers:
            if blocker not in present:
                github.add_blocked_by(reference, issue_id(blocker))
    github.add_sub_issue(parent, issue_id(reference))
    print(f"Linked {reference.url} as a sub-issue of {parent.url}.")


def sub_issues(
    github: GitHub,
    parent: IssueReference,
    plan: str,
    listed: Sequence[LabelledIssue] | None = None,
) -> list[SubIssue]:
    """Return each piece of the plan's split with what is known of its issue.

    `listed` are the parent's sub-issues, when they were just read.
    """
    if listed is None:
        listed = github.sub_issues(parent)
    states = {issue.reference: issue.open for issue in listed}
    found: list[SubIssue] = []
    for piece in pieces(plan):
        reference = piece_issue(piece, github.host)
        if reference is None:
            found.append(SubIssue(piece, None, None))
            continue
        log = IssueWorkspace.for_issue(workspace_root(), reference).read_log()
        recorded = (log or {}).get("pull_request")
        found.append(
            SubIssue(
                piece,
                reference,
                states.get(reference),
                recorded["url"] if recorded else None,
            )
        )
    return found


def all_closed(found: Sequence[SubIssue]) -> bool:
    """Whether every piece is a sub-issue, and every one of them is closed."""
    return bool(found) and all(sub.open is False for sub in found)


def table(found: Sequence[SubIssue]) -> str:
    """The sub-issues as the parent's status comment lists them."""
    rows = [
        "| Sub-issue | Repository | State | Pull request |",
        "| --- | --- | --- | --- |",
    ]
    for sub in found:
        if sub.reference is None:
            issue, state = _cell(sub.piece.title), "not filed yet"
        else:
            issue = f"{sub.reference.url} {_cell(sub.piece.title)}"
            state = {True: "open", False: "closed", None: "not linked yet"}[sub.open]
        rows.append(
            f"| {issue} | {sub.piece.repository} | {state} | "
            f"{sub.pull_request or 'none yet'} |"
        )
    return "\n".join(rows)


def _cell(text: str) -> str:
    """Text that cannot end its table cell early."""
    return text.replace("|", "\\|")


def status_table(github: GitHub, parent: IssueReference, plan: str) -> str:
    """The parent's sub-issues for its status comment, read from GitHub.

    When GitHub cannot list them, the pieces are shown without their state.
    """
    try:
        found = sub_issues(github, parent, plan)
    except GitError as error:
        logger.debug("sub-issues: GitHub did not list them: %s", error)
        found = [
            SubIssue(piece, piece_issue(piece, github.host), None)
            for piece in pieces(plan)
        ]
    return table(found)


def sub_issues_to_take(github: GitHub, parent: LabelledIssue) -> list[LabelledIssue]:
    """Return the open sub-issues Wonka filed for the parent's split.

    Only those GitHub lists as sub-issues are taken: Wonka links a piece once
    its blocked-by links are in place. Each one's blockers are looked up,
    since the listing may not count them.
    """
    plan = parent_plan(parent.reference)
    filed = {reference for _, reference in _filed(plan, github)}
    if not filed:
        return []
    return [
        replace(issue, total_blocked_by=max(issue.total_blocked_by, 1))
        for issue in github.sub_issues(parent.reference)
        if issue.open and issue.reference in filed
    ]


def tracker_reason(github: GitHub, parent: IssueReference) -> str | None:
    """Why the parent is not worked, when it is a tracker; None otherwise.

    A parent is a tracker while it has a labelled sub-issue, open or closed,
    that Wonka did not file: a person split it, so its sub-issues are worked
    instead. When GitHub cannot list them, the parent is not held back.
    """
    try:
        listed = github.sub_issues(parent)
    except GitError as error:
        logger.debug("sub-issues: GitHub did not list them: %s", error)
        return None
    if not listed:
        return None
    filed = {reference for _, reference in _filed(parent_plan(parent), github)}
    tracked = [
        issue.reference.url
        for issue in listed
        if label() in issue.labels and issue.reference not in filed
    ]
    if not tracked:
        return None
    return (
        f"Skipped: {parent.url} tracks labelled sub-issues {', '.join(tracked)}; "
        "Wonka works those instead."
    )


def with_sub_issues(
    github: GitHub, issues: Sequence[LabelledIssue]
) -> tuple[list[LabelledIssue], list[tuple[IssueReference, GitError]]]:
    """Add the sub-issues of each labelled issue after it, and theirs after them.

    Returns the issues, each once, and those whose sub-issues could not be
    listed, with why.
    """
    taken: list[LabelledIssue] = []
    seen: set[IssueReference] = set()
    failures: list[tuple[IssueReference, GitError]] = []
    pending = list(issues)
    while pending:
        issue = pending.pop(0)
        if issue.reference in seen:
            continue
        seen.add(issue.reference)
        taken.append(issue)
        try:
            found = sub_issues_to_take(github, issue)
        except GitError as error:
            failures.append((issue.reference, error))
            continue
        pending[:0] = found
    return taken, failures

"""Which repository an issue changes, and the branches that tie the two together.

An issue changes its own repository unless `[github]` `code_repositories`
lists others. Its log records the repositories it may change the first time
Wonka takes it, so a later label does not move work already started; with
several, the plan names the one it changes. A sub-issue Wonka filed for a
piece of a split changes the repository its piece names.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from wonka.git import GitHubHost, Issue, IssueReference, is_slug
from wonka.plan.sections import Piece, filed_pieces, pieces
from wonka.settings import code_repositories, label, workspace_root
from wonka.workspace.issue import IssueWorkspace
from wonka.workspace.log import IssueDetails, Log, new_log

# What follows Wonka's prefix in a branch name: the issue's repository when
# the branch is in another one, then the issue's number.
_BRANCH = re.compile(
    r"(?:(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+)/)?(?P<number>\d+)-"
)
# What follows the parent's number in the branch of one of several pieces of a
# split in one repository: the piece's number among them.
_PIECE_NUMBER = re.compile(r"(?P<number>[1-9]\d*)-")


def target_label(slug: str) -> str:
    """The label that sends an issue's changes to the repository `slug`."""
    return f"{label()}:{slug}"


@dataclass(frozen=True)
class FiledPiece:
    """A piece of a split that Wonka filed as a sub-issue of `parent`.

    `plan` is the parent's plan the piece was found in.
    """

    parent: IssueReference
    piece: Piece
    plan: str = field(compare=False, repr=False)


def issue_name(reference: IssueReference) -> str:
    """The `<owner>/<repository>#<number>` a filed piece's heading names."""
    return f"{reference.slug}#{reference.number}"


def piece_issue(piece: Piece, host: GitHubHost) -> IssueReference | None:
    """Return the issue a piece was filed as, or None before it was."""
    if not piece.issue:
        return None
    slug, _, number = piece.issue.partition("#")
    return IssueReference.from_slug(slug, int(number), host)


class WorkspacePlans:
    """The plans of the issue workspaces, in path order, each read at most once.

    A delivery or a label check that looks up several issues reads every plan
    once, not once per issue. A plan that cannot be read is left out.
    """

    def __init__(self) -> None:
        self._workspaces = IssueWorkspace.all(workspace_root())
        self._read: list[tuple[IssueWorkspace, str]] = []

    def __iter__(self) -> Iterator[tuple[IssueWorkspace, str]]:
        index = 0
        while True:
            if index < len(self._read):
                yield self._read[index]
                index += 1
                continue
            workspace = next(self._workspaces, None)
            if workspace is None:
                return
            try:
                plan = workspace.plan.read_text(encoding="utf-8")
            except OSError:
                continue
            self._read.append((workspace, plan))

    def filed_piece(self, reference: IssueReference) -> FiledPiece | None:
        """Return the piece the first plan naming the issue filed it as."""
        name = issue_name(reference)
        for workspace, plan in self:
            if name not in plan:
                continue
            for piece in filed_pieces(plan):
                if piece.issue == name:
                    number = int(workspace.root.name)
                    parent = IssueReference.from_slug(
                        workspace.slug, number, reference.host
                    )
                    return FiledPiece(parent, piece, plan)
        return None


def filed_piece(
    reference: IssueReference, plans: WorkspacePlans | None = None
) -> FiledPiece | None:
    """Return the piece of a split Wonka filed as this issue, if it did.

    The plans in the workspace say so, since Wonka names each piece it files
    after its issue there; an issue's own text could claim anything. `plans`
    are those already read for other issues.
    """
    return (WorkspacePlans() if plans is None else plans).filed_piece(reference)


def candidate_repositories(issue: Issue) -> tuple[str, ...]:
    """Return the `<owner>/<repository>`s the issue's changes may go to.

    A sub-issue Wonka filed changes the repository its piece names. Without
    `[github]` `code_repositories`, that is the issue's own repository. With
    them, the labels `<label>:<owner>/<repository>` name some of them; an
    issue without one may change any listed repository. The plan names the
    one it changes when there are several.
    """
    filed = filed_piece(issue.reference)
    if filed is not None:
        return (filed.piece.repository,)
    allowed = code_repositories()
    if not allowed:
        return (issue.reference.slug,)
    marker = target_label("")
    named = sorted(
        {name.removeprefix(marker) for name in issue.labels if name.startswith(marker)}
    )
    unlisted = [slug for slug in named if slug not in allowed]
    if unlisted:
        raise ValueError(
            f"Issue {issue.reference.url} names {', '.join(unlisted)} to change, "
            "which [github] code_repositories does not list."
        )
    return tuple(named) or allowed


def new_issue_log(issue: Issue) -> Log:
    """Start the log of an issue Wonka takes for the first time.

    It records the issue's candidate repositories; the first stands as the one
    it changes until a plan names another.
    """
    slugs = candidate_repositories(issue)
    details: IssueDetails = {
        "url": issue.reference.url,
        "number": issue.reference.number,
        "title": issue.title,
    }
    return new_log(slugs[0], details, slugs)


def branch_stem(prefix: str, issue: IssueReference, slug: str) -> str:
    """What the names of the issue's branches in the repository `slug` start with.

    A branch in another repository than the issue's names the issue's
    repository too, so it cannot be taken for one of that repository's issues.
    """
    origin = "" if issue.slug == slug else f"{issue.slug}/"
    return f"{prefix}{origin}{issue.number}-"


def branch_naming(
    prefix: str, issue: IssueReference, slug: str, title: str
) -> tuple[str, str]:
    """Return the stem and the title the issue's branches in `slug` are named after.

    A piece of a split Wonka filed is named after its parent, so the branches
    of one split share a name across repositories; any other issue after
    itself and its `title`.
    """
    filed = filed_piece(issue)
    if filed is None:
        return branch_stem(prefix, issue, slug), title
    return split_branch_stem(prefix, filed), parent_title(filed)


def split_branch_stem(prefix: str, filed: FiledPiece) -> str:
    """What the names of a filed piece's branches start with, in its repository.

    They are named after the parent and its repository, wherever the piece
    goes, so the pieces' branches read as one change. When several pieces go
    to one repository, each carries its number among them, in the order the
    parent's `## Split` lists them, so their branches differ.
    """
    sharing = _sharing(filed.plan, filed.piece.repository)
    issues = [piece.issue for piece in sharing]
    number = (
        f"{issues.index(filed.piece.issue) + 1}-"
        if len(sharing) > 1 and filed.piece.issue in issues
        else ""
    )
    return f"{prefix}{filed.parent.slug}/{filed.parent.number}-{number}"


def parent_title(filed: FiledPiece) -> str:
    """The title the branches of a filed piece are named after: its parent's.

    The piece's own title stands in while the parent's log cannot be read.
    """
    log = readable_log(filed.parent)
    return log["issue"]["title"] if log else filed.piece.title


def readable_log(issue: IssueReference) -> Log | None:
    """The issue's log, or None while it has none or it cannot be read."""
    try:
        return IssueWorkspace.for_issue(workspace_root(), issue).read_log()
    except (OSError, ValueError):
        return None


def parent_plan(parent: IssueReference) -> str:
    """The plan of a split's parent, or nothing while it has none."""
    try:
        return IssueWorkspace.for_issue(workspace_root(), parent).plan.read_text(
            encoding="utf-8"
        )
    except OSError:
        return ""


def _sharing(plan: str, slug: str) -> list[Piece]:
    """The pieces of the plan's split that go to the repository `slug`, in order."""
    return [piece for piece in pieces(plan) if piece.repository == slug]


def branch_issue(
    prefix: str, branch: str, slug: str, host: GitHubHost
) -> IssueReference | None:
    """Return the issue a branch of the repository `slug` is named after, if any.

    A branch that names its issue's repository may belong to a piece of that
    issue's split: when the issue's plan filed a piece for `slug`, the branch
    is the sub-issue's, picked by its piece number when several pieces go to
    `slug`.
    """
    if not branch.startswith(prefix):
        return None
    match = _BRANCH.match(branch, len(prefix))
    if not match:
        return None
    issue_slug = f"{match['owner']}/{match['repository']}" if match["owner"] else slug
    if not is_slug(issue_slug):
        return None
    issue = IssueReference.from_slug(issue_slug, int(match["number"]), host)
    if not match["owner"]:
        return issue
    return _piece_branch_issue(issue, branch[match.end() :], slug)


def _piece_branch_issue(
    parent: IssueReference, rest: str, slug: str
) -> IssueReference | None:
    """Return the sub-issue a branch named after `parent` belongs to in `slug`.

    `rest` is what follows the parent's number. A parent whose split filed
    nothing for `slug` keeps the branch, as one of its own; a piece number
    that names no piece, or a piece not filed yet, leads nowhere.
    """
    sharing = _sharing(parent_plan(parent), slug)
    if not any(piece.issue for piece in sharing):
        return parent
    piece = sharing[0]
    if len(sharing) > 1:
        number = _PIECE_NUMBER.match(rest)
        if number is None or int(number["number"]) > len(sharing):
            return None
        piece = sharing[int(number["number"]) - 1]
    return piece_issue(piece, parent.host)


def changes(issue: IssueReference, slug: str) -> bool:
    """Whether the issue's changes go to the repository `slug`.

    Its log says so once Wonka took it; before, only an issue of `slug`
    itself does, so a branch named after another repository's issue cannot
    lead Wonka to an issue it never took.
    """
    log = IssueWorkspace.for_issue(workspace_root(), issue).read_log()
    return (log["repository"] if log else issue.slug) == slug

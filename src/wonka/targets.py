"""Which repository an issue changes, and the branches that tie the two together.

An issue changes its own repository unless `[github]` `code_repositories`
lists others. Its log records the repositories it may change the first time
Wonka takes it, so a later label does not move work already started; with
several, the plan names the one it changes. A sub-issue Wonka filed for a
piece of a split changes the repository its piece names.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from wonka.git import GitHubHost, Issue, IssueReference, is_slug
from wonka.plan.sections import Piece, filed_pieces
from wonka.settings import code_repositories, label, workspace_root
from wonka.workspace.issue import IssueWorkspace
from wonka.workspace.log import IssueDetails, Log, new_log

# What follows Wonka's prefix in a branch name: the issue's repository when
# the branch is in another one, then the issue's number.
_BRANCH = re.compile(
    r"(?:(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+)/)?(?P<number>\d+)-"
)


def target_label(slug: str) -> str:
    """The label that sends an issue's changes to the repository `slug`."""
    return f"{label()}:{slug}"


@dataclass(frozen=True)
class FiledPiece:
    """A piece of a split that Wonka filed as a sub-issue of `parent`."""

    parent: IssueReference
    piece: Piece


def issue_name(reference: IssueReference) -> str:
    """The `<owner>/<repository>#<number>` a filed piece's heading names."""
    return f"{reference.slug}#{reference.number}"


def piece_issue(piece: Piece, host: GitHubHost) -> IssueReference | None:
    """Return the issue a piece was filed as, or None before it was."""
    if not piece.issue:
        return None
    slug, _, number = piece.issue.partition("#")
    return IssueReference.from_slug(slug, int(number), host)


def filed_piece(reference: IssueReference) -> FiledPiece | None:
    """Return the piece of a split Wonka filed as this issue, if it did.

    The plans in the workspace say so, since Wonka names each piece it files
    after its issue there; an issue's own text could claim anything.
    """
    name = issue_name(reference)
    for workspace in IssueWorkspace.all(workspace_root()):
        try:
            plan = workspace.plan.read_text(encoding="utf-8")
        except OSError:
            continue
        if name not in plan:
            continue
        for piece in filed_pieces(plan):
            if piece.issue == name:
                number = int(workspace.root.name)
                parent = IssueReference.from_slug(
                    workspace.slug, number, reference.host
                )
                return FiledPiece(parent, piece)
    return None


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


def branch_issue(
    prefix: str, branch: str, slug: str, host: GitHubHost
) -> IssueReference | None:
    """Return the issue a branch of the repository `slug` is named after, if any."""
    if not branch.startswith(prefix):
        return None
    match = _BRANCH.match(branch, len(prefix))
    if not match:
        return None
    issue_slug = f"{match['owner']}/{match['repository']}" if match["owner"] else slug
    if not is_slug(issue_slug):
        return None
    return IssueReference.from_slug(issue_slug, int(match["number"]), host)


def changes(issue: IssueReference, slug: str) -> bool:
    """Whether the issue's changes go to the repository `slug`.

    Its log says so once Wonka took it; before, only an issue of `slug`
    itself does, so a branch named after another repository's issue cannot
    lead Wonka to an issue it never took.
    """
    log = IssueWorkspace.for_issue(workspace_root(), issue).read_log()
    return (log["repository"] if log else issue.slug) == slug

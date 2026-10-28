"""Which repository an issue changes, and the branches that tie the two together.

An issue changes its own repository unless `[github]` `code_repositories`
lists others. Its log records the repository it changes, chosen the first
time Wonka takes it, so a later label does not move work already started.
"""

from __future__ import annotations

import re

from wonka.git import GitHubHost, Issue, IssueReference, is_slug
from wonka.settings import code_repositories, label, workspace_root
from wonka.workspace import IssueWorkspace

# What follows Wonka's prefix in a branch name: the issue's repository when
# the branch is in another one, then the issue's number.
_BRANCH = re.compile(
    r"(?:(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+)/)?(?P<number>\d+)-"
)


def target_label(slug: str) -> str:
    """The label that sends an issue's changes to the repository `slug`."""
    return f"{label()}:{slug}"


def code_repository(issue: Issue) -> str:
    """Return the `<owner>/<repository>` the issue's changes go to.

    Without `[github]` `code_repositories`, that is the issue's own
    repository. With them, a label `<label>:<owner>/<repository>` names one
    of them; an issue without one goes to the only repository listed, or to
    its own when that is listed.
    """
    allowed = code_repositories()
    own = issue.reference.slug
    if not allowed:
        return own
    marker = target_label("")
    named = sorted(
        {name.removeprefix(marker) for name in issue.labels if name.startswith(marker)}
    )
    url = issue.reference.url
    if len(named) > 1:
        raise ValueError(
            f"Issue {url} names several repositories to change: "
            f"{', '.join(named)}. Keep one of its `{marker}` labels."
        )
    if named:
        if named[0] not in allowed:
            raise ValueError(
                f"Issue {url} names {named[0]} to change, which [github] "
                "code_repositories does not list."
            )
        return named[0]
    if len(allowed) == 1:
        return allowed[0]
    if own in allowed:
        return own
    choices = ", ".join(f"`{target_label(slug)}`" for slug in allowed)
    raise ValueError(
        f"Issue {url} does not say which repository to change. Give it one "
        f"of the labels {choices}."
    )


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
    owner, repository = issue_slug.split("/")
    return IssueReference(owner, repository, int(match["number"]), host)


def changes(issue: IssueReference, slug: str) -> bool:
    """Whether the issue's changes go to the repository `slug`.

    Its log says so once Wonka took it; before, only an issue of `slug`
    itself does, so a branch named after another repository's issue cannot
    lead Wonka to an issue it never took.
    """
    log = IssueWorkspace.for_issue(workspace_root(), issue).read_log()
    return (log["repository"] if log else issue.slug) == slug

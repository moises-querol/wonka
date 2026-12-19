"""The issues with an open pull request, and the places left under the limit.

`work` takes an issue only while its repository has fewer of Wonka's pull
requests open than `[github]` `max_open_pull_requests` allows.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Literal

from wonka.git import GitHub, IssueReference
from wonka.settings import code_repositories, label, prefix, workspace_root
from wonka.targets import (
    WorkspacePlans,
    branch_issue,
    candidate_repositories,
    changes,
)
from wonka.workspace.issue import IssueWorkspace


def reviewed_issues(github: GitHub, slug: str) -> set[IssueReference]:
    """Return the issues whose branch in the repository `slug` has an open
    pull request."""
    return {
        issue
        for pull_request in github.pull_requests(slug)
        if (issue := branch_issue(prefix(), pull_request.branch, slug, github.host))
    }


@dataclass(frozen=True)
class Place:
    """An issue's room under the pull-request limit: a place, or a reason to wait."""

    reference: IssueReference
    outcome: Literal["go", "wait", "reserved"]
    slug: str = ""
    open_pull_requests: int = 0


class InReview:
    """The issues with an open pull request, per repository they change.

    Each repository's pull requests are listed once, the first time an issue
    that changes it is taken or a pass looks for pull requests that ended. An
    issue without an open pull request reserves a place under the limit
    before it starts and gives it back when it ends, so issues taken at once
    share the limit instead of each seeing it as reached.
    """

    def __init__(self, github: GitHub, limit: int | None) -> None:
        self.github = github
        self.limit = limit
        self.lock = threading.Lock()
        self.found: dict[str, set[IssueReference]] = {}
        self.reserved: dict[str, int] = {}
        self.at_budget: set[str] = set()

    def take_place(self, reference: IssueReference) -> Place:
        """Take a place under the limit, or say the issue has to wait for one."""
        slug = self.slug_of(reference)
        found = self.open_in(slug)
        with self.lock:
            if reference in found:
                return Place(reference, "go", slug)
            reserved = self.reserved.get(slug, 0)
            if self.limit is not None and len(found) + reserved >= self.limit:
                return Place(reference, "wait", slug, len(found))
            self.reserved[slug] = reserved + 1
            return Place(reference, "reserved", slug)

    def finish(self, place: Place, has_open_pr: bool) -> None:
        """Give back a reserved place, recording the pull request it opened."""
        with self.lock:
            if place.outcome == "reserved":
                self.reserved[place.slug] -= 1
            if has_open_pr:
                self.found.setdefault(place.slug, set()).add(place.reference)

    def first_at_budget(self, slug: str) -> bool:
        """Whether no issue of this pass waited for the budget of `slug` yet."""
        with self.lock:
            first = slug not in self.at_budget
            self.at_budget.add(slug)
            return first

    def slug_of(self, reference: IssueReference) -> str:
        """The repository `reference` changes, as its log or its labels say."""
        log = IssueWorkspace.for_issue(workspace_root(), reference).read_log()
        if log:
            return log["repository"]
        if code_repositories():
            return candidate_repositories(self.github.issue_details(reference))[0]
        return reference.slug

    def open_in(self, slug: str) -> set[IssueReference]:
        """The issues with an open pull request in `slug`, listed once."""
        with self.lock:
            found = self.found.get(slug)
        if found is not None:
            return found
        found = reviewed_issues(self.github, slug)
        with self.lock:
            return self.found.setdefault(slug, found)


def issues_in_review(github: GitHub, slug: str) -> list[IssueReference]:
    """Return the labelled issues with an open pull request in the repository
    `slug`, ordered by repository and number.

    The issues may be in other repositories, when their changes go to `slug`.
    """
    in_review = {
        issue for issue in reviewed_issues(github, slug) if changes(issue, slug)
    }
    labelled = {
        issue.reference
        for issue_slug in sorted({issue.slug for issue in in_review})
        for issue in github.labelled_issues(issue_slug, label())
    }
    plans = WorkspacePlans()
    return sorted(
        (
            reference
            for reference in in_review
            if reference in labelled or plans.filed_piece(reference) is not None
        ),
        key=lambda reference: (reference.slug, reference.number),
    )

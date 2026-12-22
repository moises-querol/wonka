"""Which issues a GitHub webhook delivery concerns, and whether it came from GitHub.

A delivery's payload is untrusted: only the event's name, the repository,
issue or pull request numbers, comment ids, branches, commits, and whether
a person sent it are read from it, and the states `conditions` parses.
Cancellation is verified against the current comment on GitHub; the step
reads everything else from GitHub, as `work` does.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from wonka.apply.cancel import is_cancel
from wonka.git import FINAL_STATUS_STATES, GitHub, IssueReference, is_slug
from wonka.plan.sections import filed_pieces
from wonka.settings import trust, workspace_root
from wonka.targets import (
    FiledPiece,
    WorkspacePlans,
    branch_issue,
    changes,
    piece_issue,
)
from wonka.workspace.issue import IssueWorkspace
from wonka.workspace.log import handled_commands

Payload = dict[str, Any]
# The account type GitHub gives a person, as opposed to a bot or organization.
_PERSON = "User"


def signed(secret: str, body: bytes, signature: str) -> bool:
    """Whether `X-Hub-Signature-256` is the body's HMAC under the secret."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={digest}", signature)


@dataclass(frozen=True)
class Router:
    """Turns events into the issues whose next step they call for.

    `in_review` lists the labelled issues with an open pull request in a
    repository; `base` is the branch whose pushes can bring conflicts, or None
    for the repository's default branch.
    """

    github: GitHub
    label: str
    prefix: str
    base: str | None
    in_review: Callable[[str], list[IssueReference]]

    def cancels(self, event: str, payload: Payload, reference: IssueReference) -> bool:
        """Verify a new cancel against GitHub, never the payload's claimed role."""
        if event != "issue_comment" or payload.get("action") not in (
            "created",
            "edited",
        ):
            return False
        identifier = (payload.get("comment") or {}).get("id")
        slug = payload_slug(payload)
        if not isinstance(identifier, int) or slug is None:
            return False
        log = IssueWorkspace.for_issue(workspace_root(), reference).read_log()
        if log and ("conversation", identifier) in handled_commands(log):
            return False
        # The comment is where the event happened: on the issue, or on a pull
        # request in the repository the issue changes.
        place = self._issue(slug, payload["issue"]["number"])
        trusted = trust()
        return any(
            comment.id == identifier and is_cancel(comment, trusted)
            for comment in self.github.issue_comments(place)
        )

    def route(self, event: str, payload: Payload) -> list[IssueReference]:
        """Return the issues an event concerns; none for any other event.

        A sub-issue Wonka filed counts as labelled. Its parent's step follows
        each of its own but a comment's or a closed pull request's, so the
        parent's status comment shows how it goes; the issue a merge closes
        starts the parent. The workspace's plans are read once for all of them.
        """
        plans = WorkspacePlans()
        found = self._route(event, payload, plans)
        if event in ("issue_comment", "pull_request"):
            return found
        with_parents: list[IssueReference] = []
        for reference in found:
            filed = plans.filed_piece(reference)
            for issue in (reference, *([filed.parent] if filed else [])):
                if issue not in with_parents:
                    with_parents.append(issue)
        return with_parents

    def _route(
        self, event: str, payload: Payload, plans: WorkspacePlans
    ) -> list[IssueReference]:
        slug = payload_slug(payload)
        if slug is None:
            return []
        action = payload.get("action")
        if event == "issues":
            return self._issues(slug, action, payload, plans)
        if event == "sub_issues":
            return self._sub_issue(slug, action, payload, plans)
        if event == "issue_comment":
            return self._comment(slug, action, payload["issue"], plans)
        if event in ("pull_request_review", "pull_request_review_comment"):
            if action == "deleted":
                return []
            return self.branch_issues(slug, payload["pull_request"]["head"]["ref"])
        if event == "pull_request":
            # The issue's step records how its pull request ended, and judges
            # a person's push to unfinished work, reading who pushed from GitHub.
            if action != "closed" and not (
                action == "synchronize" and _by_person(payload)
            ):
                return []
            return self.branch_issues(slug, payload["pull_request"]["head"]["ref"])
        if event == "check_suite":
            return self._checks(slug, action, payload["check_suite"])
        if event == "status":
            return self._status(slug, payload)
        if event == "push":
            base = self.base or payload["repository"]["default_branch"]
            if payload.get("ref") != f"refs/heads/{base}":
                return []
            return self.in_review(slug)
        return []

    def _issues(
        self, slug: str, action: object, payload: Payload, plans: WorkspacePlans
    ) -> list[IssueReference]:
        """A new label starts an issue; a sub-issue closing starts its parent
        and the pieces after it."""
        if action == "labeled":
            label = payload.get("label") or {}
            if label.get("name") != self.label:
                return []
            return [self._issue(slug, payload["issue"]["number"])]
        if action != "closed":
            return []
        filed = plans.filed_piece(self._issue(slug, payload["issue"]["number"]))
        return [] if filed is None else [*self._after(filed), filed.parent]

    def _after(self, filed: FiledPiece) -> list[IssueReference]:
        """The pieces of the parent's split that wait for this one."""
        return [
            reference
            for piece in filed_pieces(filed.plan)
            if filed.piece.title in piece.after
            and (reference := piece_issue(piece, self.github.host)) is not None
        ]

    def _sub_issue(
        self, slug: str, action: object, payload: Payload, plans: WorkspacePlans
    ) -> list[IssueReference]:
        """A piece Wonka filed and made a sub-issue starts once it is one."""
        if action != "sub_issue_added":
            return []
        named = str((payload.get("sub_issue_repo") or {}).get("full_name") or "")
        reference = self._issue(
            named if is_slug(named) else slug, payload["sub_issue"]["number"]
        )
        return [reference] if plans.filed_piece(reference) else []

    def _comment(
        self, slug: str, action: object, issue: Payload, plans: WorkspacePlans
    ) -> list[IssueReference]:
        if action not in ("created", "edited"):
            return []
        number = int(issue["number"])
        if "pull_request" in issue:
            pull_request = self.github.read_pull_request(slug, number)
            return self.branch_issues(slug, pull_request.branch)
        labels = {label.get("name") for label in issue.get("labels") or []}
        reference = self._issue(slug, number)
        if self.label in labels or plans.filed_piece(reference):
            return [reference]
        return []

    def _checks(
        self, slug: str, action: object, suite: Payload
    ) -> list[IssueReference]:
        if action != "completed":
            return []
        branches = [
            str((pull_request.get("head") or {}).get("ref") or "")
            for pull_request in suite.get("pull_requests") or []
            if (pull_request.get("head") or {}).get("sha") == suite.get("head_sha")
        ]
        return self._issues_of(slug, branches)

    def _status(self, slug: str, payload: Payload) -> list[IssueReference]:
        return self._issues_of(slug, final_status_branches(payload))

    def _issues_of(self, slug: str, branches: list[str]) -> list[IssueReference]:
        """The issues of these branches, each counted once."""
        found: list[IssueReference] = []
        for branch in branches:
            for reference in self.branch_issues(slug, branch):
                if reference not in found:
                    found.append(reference)
        return found

    def _issue(self, slug: str, number: object) -> IssueReference:
        return IssueReference.from_slug(slug, int(str(number)), self.github.host)

    def branch_issues(self, slug: str, branch: str) -> list[IssueReference]:
        """The issue a branch under Wonka's prefix belongs to, if it is one.

        A branch named after an issue of another repository counts only when
        that issue changes `slug`.
        """
        issue = branch_issue(self.prefix, branch, slug, self.github.host)
        return [issue] if issue and changes(issue, slug) else []


def _by_person(payload: Payload) -> bool:
    """Whether a person's account sent the delivery, rather than a bot's."""
    return (payload.get("sender") or {}).get("type") == _PERSON


def payload_slug(payload: Payload) -> str | None:
    """Return the repository a delivery names, when it names one properly."""
    repository = payload.get("repository") or {}
    slug = str(repository.get("full_name") or "")
    return slug if is_slug(slug) else None


def final_status_branches(payload: Payload) -> list[str]:
    """Return the branches a final commit status names; none while it is pending."""
    if payload.get("state") not in FINAL_STATUS_STATES:
        return []
    return [str(branch.get("name") or "") for branch in payload.get("branches") or []]

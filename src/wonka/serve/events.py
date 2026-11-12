"""Which issues a GitHub webhook delivery concerns, and whether it came from GitHub.

A delivery's payload is untrusted: only the event's name, the repository,
issue or pull request numbers, comment ids, branches, and commits are read
from it. Cancellation is verified against the current comment on GitHub;
the step reads everything else from GitHub, as `work` does.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from wonka.apply.cancel import is_cancel
from wonka.git import FINAL_STATUS_STATES, GitHub, IssueReference, is_slug
from wonka.settings import trust, workspace_root
from wonka.targets import branch_issue, changes
from wonka.workspace.issue import IssueWorkspace
from wonka.workspace.log import handled_commands

Payload = dict[str, Any]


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
        """Return the issues an event concerns; none for any other event."""
        slug = payload_slug(payload)
        if slug is None:
            return []
        action = payload.get("action")
        if event == "issues":
            label = payload.get("label") or {}
            if action != "labeled" or label.get("name") != self.label:
                return []
            return [self._issue(slug, payload["issue"]["number"])]
        if event == "issue_comment":
            return self._comment(slug, action, payload["issue"])
        if event in ("pull_request_review", "pull_request_review_comment"):
            if action == "deleted":
                return []
            return self._branch(slug, payload["pull_request"]["head"]["ref"])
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

    def _comment(
        self, slug: str, action: object, issue: Payload
    ) -> list[IssueReference]:
        if action not in ("created", "edited"):
            return []
        number = int(issue["number"])
        if "pull_request" in issue:
            pull_request = self.github.read_pull_request(slug, number)
            return self._branch(slug, pull_request.branch)
        labels = {label.get("name") for label in issue.get("labels") or []}
        return [self._issue(slug, number)] if self.label in labels else []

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
            for reference in self._branch(slug, branch):
                if reference not in found:
                    found.append(reference)
        return found

    def _issue(self, slug: str, number: object) -> IssueReference:
        return IssueReference.from_slug(slug, int(str(number)), self.github.host)

    def _branch(self, slug: str, branch: str) -> list[IssueReference]:
        """The issue a branch under Wonka's prefix belongs to, if it is one.

        A branch named after an issue of another repository counts only when
        that issue changes `slug`.
        """
        issue = branch_issue(self.prefix, branch, slug, self.github.host)
        return [issue] if issue and changes(issue, slug) else []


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

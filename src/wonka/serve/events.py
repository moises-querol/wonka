"""Which issues a GitHub webhook delivery concerns, and whether it came from GitHub.

A delivery's payload is untrusted: only the event's name, the repository,
issue or pull request numbers, comment ids, branches, and commits are read
from it. Cancellation is verified against the current comment on GitHub;
the step reads everything else from GitHub, as `work` does.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from wonka.git import GitHub, IssueReference
from wonka.implement.cancel import is_cancel
from wonka.settings import trust, workspace_root
from wonka.workspace import IssueWorkspace

_SLUG = re.compile(r"(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+)")
Payload = dict[str, Any]


def signed(secret: str, body: bytes, signature: str) -> bool:
    """Whether `X-Hub-Signature-256` is the body's HMAC under the secret."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={digest}", signature)


@dataclass(frozen=True)
class Router:
    """Turns events into the issues whose next step they call for.

    `in_review` lists a repository's labelled issues with an open pull
    request; `base` is the branch whose pushes can bring conflicts, or None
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
        if not isinstance(identifier, int):
            return False
        log = IssueWorkspace.for_issue(workspace_root(), reference).read_log()
        if log and any(
            entry["kind"] == "conversation" and entry["id"] == identifier
            for entry in log.get("commands", [])
        ):
            return False
        place = self._issue(reference.slug, payload["issue"]["number"])
        return any(
            comment.id == identifier and is_cancel(comment, trust())
            for comment in self.github.issue_comments(place)
        )

    def route(self, event: str, payload: Payload) -> list[IssueReference]:
        """Return the issues an event concerns; none for any other event."""
        slug = _slug(payload)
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
        found: list[IssueReference] = []
        for pull_request in suite.get("pull_requests") or []:
            head = pull_request.get("head") or {}
            if head.get("sha") != suite.get("head_sha"):
                continue
            for reference in self._branch(slug, str(head.get("ref") or "")):
                if reference not in found:
                    found.append(reference)
        return found

    def _issue(self, slug: str, number: object) -> IssueReference:
        owner, repository = slug.split("/")
        return IssueReference(owner, repository, int(str(number)), self.github.host)

    def _branch(self, slug: str, branch: str) -> list[IssueReference]:
        """The issue a branch under Wonka's prefix belongs to, if it is one."""
        match = re.match(rf"{re.escape(self.prefix)}(\d+)-", branch)
        return [self._issue(slug, match[1])] if match else []


def _slug(payload: Payload) -> str | None:
    repository = payload.get("repository") or {}
    match = _SLUG.fullmatch(str(repository.get("full_name") or ""))
    if not match or {match["owner"], match["repository"]} & {".", ".."}:
        return None
    return match[0]

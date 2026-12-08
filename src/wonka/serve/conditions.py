"""What a delivery says of a pull request's checks, review, or mergeability.

`check_suite`, `check_run`, `status`, `pull_request_review`, and
`pull_request` deliveries each tell one part of a pull request's condition.
A delivery is untrusted, so only enum values parsed from it are kept, dated
when serve learned them; nothing it says is copied.

A delivery tells of one check, never of them all, so the latest one counts,
except that a passing check never clears a failing one: only a check that
starts again, or a new head commit, does.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from wonka.git import Check
from wonka.serve.events import Payload
from wonka.store import Checks, Mergeable, PullRequestCondition, Review

# A pull request's actions that give it a new head, whose checks start again.
_NEW_HEAD = ("opened", "reopened", "synchronize")
_STATUSES: dict[object, Checks] = {
    "pending": "pending",
    "success": "passing",
    "failure": "failing",
    "error": "failing",
}
_REVIEWS: dict[object, Review] = {
    "approved": "approved",
    "changes_requested": "changes_requested",
}


@dataclass(frozen=True)
class Observation:
    """One part or more of the condition of the pull request on `branch`.

    `number` is the pull request's, or None when the delivery names none, as
    a commit status does.
    """

    branch: str
    number: int | None
    checks: Checks | None = None
    review: Review | None = None
    mergeable: Mergeable | None = None

    def apply(self, condition: PullRequestCondition, at: str) -> PullRequestCondition:
        """The condition once this is learned at `at`."""
        checks = self.checks
        if checks == "passing" and condition.checks == "failing":
            checks = None
        return condition.learned(at, checks, self.review, self.mergeable)


def observations(event: str, payload: Payload) -> list[Observation]:
    """What a delivery says of the pull requests it names; none for others."""
    action = payload.get("action")
    if event in ("check_run", "check_suite"):
        found = payload.get(event)
        if not isinstance(found, dict):
            return []
        checks = _check(event, action, found)
        if checks is None:
            return []
        return [
            Observation(branch, number, checks=checks)
            for branch, number in _pull_requests(found)
        ]
    if event == "status":
        checks = _STATUSES.get(payload.get("state"))
        if checks is None:
            return []
        return [
            Observation(branch["name"], None, checks=checks)
            for branch in _list(payload.get("branches"))
            if isinstance(branch.get("name"), str)
        ]
    pull_request = payload.get("pull_request")
    head = _named(pull_request)
    if head is None or not isinstance(pull_request, dict):
        return []
    if event == "pull_request_review":
        review = _review(action, payload.get("review"))
        return [] if review is None else [Observation(*head, review=review)]
    if event == "pull_request":
        return _pull_request(action, pull_request, head)
    return []


def _check(event: str, action: object, found: Payload) -> Checks | None:
    """The checks a check run or a suite of them says the pull request has."""
    if event == "check_suite" and action in ("requested", "rerequested"):
        return "pending"
    status, conclusion = found.get("status"), found.get("conclusion")
    if not isinstance(status, str) or not isinstance(conclusion, (str, type(None))):
        return None
    check = Check(0, "", status, conclusion)
    if check.pending:
        return "pending"
    if check.failed:
        return "failing"
    return "passing" if check.passed else None


def _pull_requests(found: Payload) -> Iterable[tuple[str, int]]:
    """The pull requests a check names whose head is the commit it ran on."""
    for pull_request in _list(found.get("pull_requests")):
        named = _named(pull_request)
        if named is not None and pull_request["head"].get("sha") == found.get(
            "head_sha"
        ):
            yield named


def _review(action: object, review: object) -> Review | None:
    if action == "dismissed":
        return "none"
    if action not in ("submitted", "edited") or not isinstance(review, dict):
        return None
    state = review.get("state")
    return _REVIEWS.get(state.lower() if isinstance(state, str) else None)


def _pull_request(
    action: object, pull_request: Payload, head: tuple[str, int]
) -> list[Observation]:
    """Its mergeability; with a new head, its checks start again too.

    GitHub computes mergeability after it answers, so a null one means
    unknown only after a new head, and nothing otherwise.
    """
    if action == "closed":
        return []
    mergeable = pull_request.get("mergeable")
    new_head = action in _NEW_HEAD
    value: Mergeable | None = (
        "clean" if mergeable is True else "conflict" if mergeable is False else None
    )
    if value is None and new_head:
        value = "unknown"
    checks: Checks | None = "pending" if new_head else None
    if value is None and checks is None:
        return []
    return [Observation(*head, checks=checks, mergeable=value)]


def _named(pull_request: object) -> tuple[str, int] | None:
    """The head branch and number of a pull request, when it names both."""
    if not isinstance(pull_request, dict):
        return None
    head = pull_request.get("head")
    number = pull_request.get("number")
    if not isinstance(head, dict) or type(number) is not int:
        return None
    branch = head.get("ref")
    return (branch, number) if isinstance(branch, str) else None


def _list(value: object) -> list[Payload]:
    """The objects of a list in a payload, skipping anything else."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]

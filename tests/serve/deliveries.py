"""Deliveries and steps shared by the serve tests."""

from __future__ import annotations

import hashlib
import hmac
import json
from http import HTTPStatus
from typing import Any

from wonka.git import IssueReference
from wonka.serve.command import Receiver

SECRET = "hush"


REPOSITORY = {"full_name": "acme/widgets", "default_branch": "main"}


ISSUE = IssueReference("acme", "widgets", 42)


PUSH = "11111111-1111-1111-1111-111111111111"


STATUS = "22222222-2222-2222-2222-222222222222"


LABELLED = "33333333-3333-3333-3333-333333333333"


def _ignore(reference: IssueReference) -> None:
    """Stand in for the command acknowledgements a test does not look at."""


def signature(body: bytes, secret: str = SECRET) -> str:
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


class Steps:
    """Records the issues whose steps the queue took, and can fail one."""

    def __init__(self) -> None:
        self.taken: list[IssueReference] = []
        self.failing: set[int] = set()

    def __call__(self, reference: IssueReference) -> None:
        self.taken.append(reference)
        if reference.number in self.failing:
            raise RuntimeError("the model is down")


def comment(number: int, label: str, action: str = "created") -> dict[str, Any]:
    """An `issue_comment` payload on an issue with one label."""
    return {"action": action, "issue": {"number": number, "labels": [{"name": label}]}}


def deliver(
    receiver: Receiver, event: str, payload: dict[str, Any], delivery: str = ""
) -> str:
    """Deliver an event, route it as the routing thread would, return its line."""
    body = json.dumps({"repository": REPOSITORY, **payload}).encode()
    status = receiver.deliver(event, signature(body), body, delivery)
    assert status == HTTPStatus.ACCEPTED
    return receiver.route_next()


def waiting(receiver: Receiver) -> list[int]:
    return [reference.number for reference in receiver.queue.waiting]

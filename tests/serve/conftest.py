"""Fixtures shared by the serve tests."""

from __future__ import annotations

import pytest
from deliveries import ISSUE, SECRET, Steps, _ignore
from fake_github import FakeGitHub

from wonka import settings
from wonka.git import IssueReference, LabelledIssue, PullRequest
from wonka.serve.command import Receiver, StepQueue
from wonka.serve.events import Router
from wonka.serve.store import DeliveryStore


@pytest.fixture
def store() -> DeliveryStore:
    """The deliveries the receiver stores, in the test's workspace."""
    return DeliveryStore(settings.workspace_root())


@pytest.fixture
def slept() -> list[float]:
    """The delays a receiver waited between attempts, recorded, not waited."""
    return []


@pytest.fixture
def steps() -> Steps:
    return Steps()


@pytest.fixture
def receiver(
    github: FakeGitHub, steps: Steps, store: DeliveryStore, slept: list[float]
) -> Receiver:
    github.open_pull_requests = [
        PullRequest(7, "https://github.com/acme/widgets/pull/7", branch="wonka/42-x"),
        PullRequest(8, "https://github.com/acme/widgets/pull/8", branch="feature/9"),
    ]
    github.labelled = [
        LabelledIssue(ISSUE),
        LabelledIssue(IssueReference("acme", "widgets", 43)),
    ]

    def in_review(slug: str) -> list[IssueReference]:
        return [ISSUE]

    router = Router(github, "wonka", "wonka/", None, in_review)  # type: ignore[arg-type]
    return Receiver(
        SECRET, router, StepQueue(steps, _ignore), store, sleep=slept.append
    )

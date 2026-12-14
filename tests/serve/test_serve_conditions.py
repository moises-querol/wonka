"""What serve learns of a pull request's condition from each delivery."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from deliveries import ISSUE, deliver

from wonka import settings
from wonka.serve.command import Receiver
from wonka.serve.conditions import Observation, observations
from wonka.store import PullRequestCondition

PAYLOADS = Path(__file__).parent / "payloads"


def _payload(name: str) -> dict[str, Any]:
    return json.loads((PAYLOADS / f"{name}.json").read_text())


def _event(name: str) -> str:
    return next(
        event
        for event in (
            "pull_request_review",
            "pull_request",
            "check_suite",
            "check_run",
            "status",
        )
        if name.startswith(event)
    )


@pytest.fixture
def in_store() -> None:
    """Issue 42, in the store with its pull request 7 open."""
    settings.workspace_store().save_log(
        ISSUE,
        {
            "version": 1,
            "repository": "acme/widgets",
            "status": "pr_open",
            "pull_request": {"number": 7, "url": "u"},
        },
    )


def _learn(receiver: Receiver, *names: str) -> PullRequestCondition | None:
    for name in names:
        deliver(receiver, _event(name), _payload(name))
    return settings.workspace_store().pull_request_condition(ISSUE)


def _values(condition: PullRequestCondition | None) -> tuple[object, ...]:
    assert condition is not None
    return (condition.checks, condition.review, condition.mergeable)


@pytest.mark.parametrize(
    ("names", "values"),
    [
        (["check_run_created"], ("pending", None, None)),
        (["check_run_completed_failure"], ("failing", None, None)),
        (["check_run_completed_success"], ("passing", None, None)),
        (["check_suite_completed_success"], ("passing", None, None)),
        (["check_suite_rerequested"], ("pending", None, None)),
        (["status_pending"], ("pending", None, None)),
        (["status_error"], ("failing", None, None)),
        (["status_success"], ("passing", None, None)),
        (["pull_request_review_approved"], (None, "approved", None)),
        (
            ["pull_request_review_changes_requested"],
            (None, "changes_requested", None),
        ),
        (
            ["pull_request_review_approved", "pull_request_review_dismissed"],
            (None, "none", None),
        ),
        (
            ["pull_request_review_approved", "pull_request_review_commented"],
            (None, "approved", None),
        ),
        (["pull_request_synchronize"], ("pending", None, "unknown")),
        (["pull_request_edited_conflict"], (None, None, "conflict")),
        (["pull_request_labeled_clean"], (None, None, "clean")),
    ],
)
def test_each_delivery_teaches_its_part(
    receiver: Receiver, in_store: None, names: list[str], values: tuple[object, ...]
) -> None:
    assert _values(_learn(receiver, *names)) == values


def test_a_passing_check_does_not_clear_a_failing_one(
    receiver: Receiver, in_store: None
) -> None:
    condition = _learn(
        receiver, "check_run_completed_failure", "check_suite_completed_success"
    )

    assert _values(condition) == ("failing", None, None)


def test_a_check_started_again_or_a_new_head_clears_a_failure(
    receiver: Receiver, in_store: None
) -> None:
    assert _values(
        _learn(receiver, "status_error", "check_run_created", "status_success")
    ) == ("passing", None, None)
    assert _values(
        _learn(receiver, "status_error", "pull_request_synchronize", "status_success")
    ) == ("passing", None, "unknown")


def test_only_the_time_of_a_change_is_kept(receiver: Receiver, in_store: None) -> None:
    first = _learn(receiver, "status_error")
    again = _learn(receiver, "check_run_completed_failure")

    assert again == first
    assert first is not None
    assert first.checks_at is not None


def test_a_pull_request_not_in_the_store_is_not_learned(receiver: Receiver) -> None:
    assert _learn(receiver, "status_error", "pull_request_review_approved") is None
    assert settings.workspace_store().issues() == []


def test_another_pull_request_of_the_branch_is_not_learned(
    receiver: Receiver, in_store: None
) -> None:
    payload = _payload("pull_request_review_approved")
    payload["pull_request"]["number"] = 8

    deliver(receiver, "pull_request_review", payload)

    assert settings.workspace_store().pull_request_condition(ISSUE) is None


def test_a_branch_outside_the_prefix_is_not_learned(
    receiver: Receiver, in_store: None
) -> None:
    payload = _payload("status_error")
    payload["branches"][0]["name"] = "feature/42-x"

    deliver(receiver, "status", payload)

    assert settings.workspace_store().pull_request_condition(ISSUE) is None


def test_learning_comes_before_the_step_the_delivery_queues(
    receiver: Receiver, in_store: None
) -> None:
    line = deliver(receiver, "check_suite", _payload("check_suite_completed_success"))

    assert line == "acme/widgets#42 queued"
    assert _values(settings.workspace_store().pull_request_condition(ISSUE)) == (
        "passing",
        None,
        None,
    )


@pytest.mark.parametrize(
    ("event", "payload"),
    [
        ("status", {"state": "weird", "branches": [{"name": "wonka/42-x"}]}),
        ("status", {"state": "failure", "branches": "wonka/42-x"}),
        ("check_run", {"action": "completed", "check_run": "x"}),
        (
            "check_run",
            {
                "action": "completed",
                "check_run": {
                    "status": "completed",
                    "conclusion": "cancelled",
                    "head_sha": "a",
                    "pull_requests": [{"number": 7, "head": {"ref": "b", "sha": "a"}}],
                },
            },
        ),
        (
            "check_suite",
            {
                "action": "completed",
                "check_suite": {
                    "status": "completed",
                    "conclusion": "failure",
                    "head_sha": "new",
                    "pull_requests": [
                        {"number": 7, "head": {"ref": "b", "sha": "old"}}
                    ],
                },
            },
        ),
        (
            "pull_request_review",
            {
                "action": "submitted",
                "review": {"state": "approved"},
                "pull_request": {"number": "7", "head": {"ref": "b"}},
            },
        ),
        (
            "pull_request",
            {
                "action": "closed",
                "pull_request": {"number": 7, "mergeable": True, "head": {"ref": "b"}},
            },
        ),
        ("push", {"ref": "refs/heads/main"}),
    ],
    ids=[
        "unknown-state",
        "branches-not-a-list",
        "run-not-an-object",
        "cancelled",
        "stale-head",
        "number-not-an-integer",
        "closed",
        "other-event",
    ],
)
def test_a_payload_that_says_nothing_valid_teaches_nothing(
    event: str, payload: dict[str, Any]
) -> None:
    assert observations(event, payload) == []


def test_an_observation_keeps_only_parsed_values() -> None:
    [seen] = observations("status", _payload("status_error"))

    assert seen == Observation("wonka/42-x", None, checks="failing")

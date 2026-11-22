"""A delivery stays stored until the steps it queued finish, and comes back
after a restart; one GitHub sends again starts no second step."""

from __future__ import annotations

import hashlib
import hmac
import json
from http import HTTPStatus
from typing import Any

import pytest
from fake_github import FakeGitHub

from wonka import settings
from wonka.git import GitError, IssueReference
from wonka.serve.command import Receiver, StepQueue
from wonka.serve.events import Payload, Router
from wonka.serve.store import Delivery, DeliveryStore

SECRET = "hush"
REPOSITORY = {"full_name": "acme/widgets", "default_branch": "main"}
ISSUE = IssueReference("acme", "widgets", 42)
OTHER = IssueReference("acme", "widgets", 43)
IDS = [f"{n:08d}-0000-4000-8000-000000000000" for n in range(1, 10)]


class CancellingRouter(Router):
    """Routes as serve does, and reads a cancel from the test's payload."""

    failures: list[GitError]

    def cancels(self, event: str, payload: Payload, reference: IssueReference) -> bool:
        return bool(payload.get("cancel"))

    def route(self, event: str, payload: Payload) -> list[IssueReference]:
        if self.failures:
            raise self.failures.pop(0)
        if event == "issues" and "numbers" in payload:
            return [self._issue("acme/widgets", n) for n in payload["numbers"]]
        return super().route(event, payload)


class Steps:
    """Records the steps and acknowledgements taken, in order."""

    def __init__(self) -> None:
        self.taken: list[str] = []

    def step(self, reference: IssueReference) -> None:
        self.taken.append(f"step {reference.number}")

    def commands(self, reference: IssueReference) -> None:
        self.taken.append(f"commands {reference.number}")


@pytest.fixture
def steps() -> Steps:
    return Steps()


def make_receiver(
    github: FakeGitHub, steps: Steps, slept: list[float], store: DeliveryStore
) -> Receiver:
    router = CancellingRouter(github, "wonka", "wonka/", None, lambda slug: [])  # type: ignore[arg-type]
    router.failures = []
    queue = StepQueue(steps.step, steps.commands)
    return Receiver(SECRET, router, queue, store, sleep=slept.append)


@pytest.fixture
def receiver(
    github: FakeGitHub, steps: Steps, slept: list[float], store: DeliveryStore
) -> Receiver:
    return make_receiver(github, steps, slept, store)


def restart(receiver: Receiver, steps: Steps, slept: list[float]) -> Receiver:
    """A new receiver over the same workspace, as `serve` makes when it starts."""
    store = DeliveryStore(settings.workspace_root())
    return make_receiver(receiver.router.github, steps, slept, store)  # type: ignore[arg-type]


def body(payload: dict[str, Any]) -> bytes:
    return json.dumps({"repository": REPOSITORY, **payload}).encode()


def signature(data: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), data, hashlib.sha256).hexdigest()


def send(receiver: Receiver, delivery: str, payload: dict[str, Any]) -> HTTPStatus:
    data = body(payload)
    return receiver.deliver("issues", signature(data), data, delivery)


def labelled(number: int = 42, **extra: object) -> dict[str, Any]:
    return {
        "action": "labeled",
        "label": {"name": "wonka"},
        "issue": {"number": number},
        **extra,
    }


def stored(receiver: Receiver) -> list[str]:
    return [delivery.id for delivery in receiver.store.pending()]


class Unreachable:
    """A router that fails the test if the request thread routes a delivery."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"the request thread used the router's {name}")


def test_a_delivery_is_on_disk_before_it_is_answered(receiver: Receiver) -> None:
    receiver.router = Unreachable()  # type: ignore[assignment]

    assert send(receiver, IDS[0], labelled()) == HTTPStatus.ACCEPTED

    assert DeliveryStore(settings.workspace_root()).pending() == [
        Delivery(IDS[0], "issues", json.loads(body(labelled())))
    ]


def test_a_wrong_signature_or_unreadable_json_stores_nothing(
    receiver: Receiver,
) -> None:
    data = body(labelled())
    assert receiver.deliver("issues", "sha256=0", data, IDS[0]) == 401
    assert receiver.deliver("issues", signature(b"{"), b"{", IDS[1]) == 400

    assert stored(receiver) == []
    assert receiver.deliveries.empty()
    assert send(receiver, IDS[0], labelled()) == HTTPStatus.ACCEPTED


def test_a_delivery_stays_stored_until_its_step_finishes(
    receiver: Receiver, steps: Steps
) -> None:
    send(receiver, IDS[0], labelled())

    assert receiver.route_next() == "acme/widgets#42 queued"
    assert stored(receiver) == [IDS[0]]
    receiver.queue.run_next()

    assert steps.taken == ["step 42"]
    assert stored(receiver) == []


def test_a_delivery_that_queues_no_step_is_done_once_routed(
    receiver: Receiver, steps: Steps
) -> None:
    send(receiver, IDS[0], {"action": "labeled", "label": {"name": "bug"}})

    assert receiver.route_next() == "no step"

    assert stored(receiver) == []


def test_a_burst_starts_one_step_that_finishes_every_delivery_of_it(
    receiver: Receiver, steps: Steps
) -> None:
    for identifier in IDS[:3]:
        send(receiver, identifier, labelled())
    for _ in range(3):
        receiver.route_next()
    assert receiver.queue.waiting == [ISSUE]

    def during_the_step(reference: IssueReference) -> None:
        # A delivery while the step runs waits for the next step.
        send(receiver, IDS[3], labelled())
        assert receiver.route_next() == "acme/widgets#42 queued"
        steps.step(reference)

    receiver.queue.take = during_the_step
    receiver.queue.run_next()

    assert steps.taken == ["step 42"]
    assert stored(receiver) == [IDS[3]]
    receiver.queue.take = steps.step
    receiver.queue.run_next()
    assert stored(receiver) == []


def test_a_delivery_for_two_issues_waits_for_both_steps(
    receiver: Receiver,
) -> None:
    send(receiver, IDS[0], labelled(numbers=[42, 43]))
    receiver.route_next()

    receiver.queue.run_next()
    assert stored(receiver) == [IDS[0]]
    receiver.queue.run_next()
    assert stored(receiver) == []


def test_a_cancel_goes_first_and_finishes_the_work_it_removed(
    receiver: Receiver, steps: Steps
) -> None:
    send(receiver, IDS[0], labelled(43))
    send(receiver, IDS[1], labelled(42))
    send(receiver, IDS[2], labelled(42, cancel=True))
    for _ in range(3):
        receiver.route_next()

    receiver.queue.run_next()

    assert steps.taken == ["commands 42"]
    assert stored(receiver) == [IDS[0]]
    receiver.queue.run_next()
    assert steps.taken == ["commands 42", "step 43"]
    assert stored(receiver) == []


def test_a_restart_routes_the_stored_deliveries_again_in_order(
    receiver: Receiver, steps: Steps, slept: list[float]
) -> None:
    send(receiver, IDS[0], labelled(43))
    send(receiver, IDS[1], labelled(42))
    receiver.route_next()  # the crash comes before 43's step, and 42's routing

    after = restart(receiver, steps, slept)

    assert after.recover() == 2
    send(after, IDS[2], labelled(44))
    assert [after.route_next() for _ in range(3)] == [
        "acme/widgets#43 queued",
        "acme/widgets#42 queued",
        "acme/widgets#44 queued",
    ]
    for _ in range(3):
        after.queue.run_next()
    assert steps.taken == ["step 43", "step 42", "step 44"]
    assert stored(after) == []


def test_a_step_a_crash_cut_short_starts_again(
    receiver: Receiver, steps: Steps, slept: list[float]
) -> None:
    send(receiver, IDS[0], labelled())
    receiver.route_next()

    def crash(reference: IssueReference) -> None:
        steps.step(reference)
        raise SystemExit  # the process dies in the middle of the step

    receiver.queue.take = crash
    with pytest.raises(SystemExit):
        receiver.queue.run_next()
    after = restart(receiver, steps, slept)
    after.recover()
    after.route_next()
    after.queue.run_next()

    assert steps.taken == ["step 42", "step 42"]
    assert stored(after) == []


def test_a_delivery_sent_again_starts_no_second_step(
    receiver: Receiver, steps: Steps, slept: list[float], capsys: Any
) -> None:
    send(receiver, IDS[0], labelled())
    assert send(receiver, IDS[0], labelled()) == HTTPStatus.ACCEPTED
    receiver.route_next()
    receiver.queue.run_next()
    after = restart(receiver, steps, slept)

    assert send(after, IDS[0], labelled()) == HTTPStatus.ACCEPTED

    assert after.deliveries.empty()
    assert steps.taken == ["step 42"]
    assert (
        capsys.readouterr()
        .err.splitlines()
        .count(f"issues: ignored: delivery {IDS[0]} came before")
        == 2
    )


def test_a_git_error_is_tried_again_with_a_growing_delay(
    receiver: Receiver, slept: list[float], capsys: Any
) -> None:
    receiver.router.failures = [GitError("HTTP 502"), GitError("HTTP 502")]  # type: ignore[attr-defined]
    send(receiver, IDS[0], labelled())

    assert receiver.route_next() == "acme/widgets#42 queued"

    assert slept == [2, 4]
    assert capsys.readouterr().err.splitlines()[0] == (
        f"issues: delivery {IDS[0]} not routed, trying again in 2s: HTTP 502"
    )


def test_a_git_error_every_time_drops_the_delivery_with_its_id(
    receiver: Receiver, slept: list[float], capsys: Any
) -> None:
    receiver.router.failures = [GitError("HTTP 502")] * 5  # type: ignore[attr-defined]
    send(receiver, IDS[0], labelled())

    receiver.route_next()

    assert slept == [2, 4, 8, 16]
    assert capsys.readouterr().err.splitlines()[-1] == (
        f"issues: dropped delivery {IDS[0]} after 5 attempts: HTTP 502"
    )
    assert stored(receiver) == []
    assert receiver.queue.waiting == []


def test_a_payload_without_the_fields_routing_reads_is_dropped_at_once(
    receiver: Receiver, slept: list[float]
) -> None:
    send(receiver, IDS[0], {"action": "labeled", "label": {"name": "wonka"}})

    assert receiver.route_next() == (
        f"dropped delivery {IDS[0]}: unreadable payload ('issue')"
    )
    assert slept == []
    assert stored(receiver) == []


def test_a_stop_while_waiting_to_try_again_keeps_the_delivery(
    receiver: Receiver,
) -> None:
    receiver.router.failures = [GitError("HTTP 502")]  # type: ignore[attr-defined]
    receiver.sleep = lambda seconds: receiver.stop()
    send(receiver, IDS[0], labelled())

    assert receiver.route_next() == "stopped"

    assert stored(receiver) == [IDS[0]]
    assert receiver.queue.waiting == []

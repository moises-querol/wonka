"""On SIGTERM, serve refuses new deliveries, takes no new step, and gives the
running steps `[serve] shutdown_seconds` before it exits 0."""

from __future__ import annotations

import json
import signal
import threading
from http import HTTPStatus
from typing import Any

import pytest
from deliveries import ISSUE, REPOSITORY, SECRET, _ignore, signature
from fake_github import FakeGitHub
from helpers import configure, stamped

from wonka import cli, settings
from wonka.git import GitError, IssueReference
from wonka.output import stamped_output
from wonka.serve import command as serve_command
from wonka.serve.command import Receiver, Server, StepQueue
from wonka.serve.events import Router
from wonka.serve.store import DeliveryStore
from wonka.store import SchemaChangedError

DELIVERY = "72d3162e-cc78-11e3-81ab-4c9367dc0958"
LABELLED = {
    "repository": REPOSITORY,
    "action": "labeled",
    "label": {"name": "wonka"},
    "issue": {"number": 42},
}


def signed_body() -> tuple[bytes, str]:
    body = json.dumps(LABELLED).encode()
    return body, signature(body)


def test_a_shutting_down_server_refuses_deliveries_and_stores_none(
    github: FakeGitHub, store: DeliveryStore, capsys: pytest.CaptureFixture[str]
) -> None:
    router = Router(github, "wonka", "wonka/", None, lambda slug: [])  # type: ignore[arg-type]
    receiver = Receiver(SECRET, router, StepQueue(_ignore, _ignore), store)
    receiver.stop()
    body, signature = signed_body()

    status = receiver.deliver("issues", signature, body, DELIVERY)

    assert status == HTTPStatus.SERVICE_UNAVAILABLE
    assert store.pending() == []
    assert "issues: refused: the server is shutting down" in capsys.readouterr().err


def test_a_stopped_queue_takes_no_new_step_and_lets_a_running_one_finish() -> None:
    started, release = threading.Event(), threading.Event()
    taken: list[int] = []

    def take(reference: IssueReference) -> None:
        started.set()
        assert release.wait(5)
        taken.append(reference.number)

    queue = StepQueue(take, _ignore)
    queue.add(ISSUE)
    queue.start(1)
    assert started.wait(5)
    queue.add(IssueReference("acme", "widgets", 43))

    queue.stop()
    assert queue.drain(0) is False
    release.set()

    assert queue.drain(5) is True
    queue.threads[0].join(5)
    assert not queue.threads[0].is_alive()
    assert taken == [42]
    assert queue.waiting == [IssueReference("acme", "widgets", 43)]


def test_a_drained_queue_has_recorded_the_deliveries_of_its_finished_steps() -> None:
    recording, release = threading.Event(), threading.Event()
    recorded: list[str] = []

    def record(deliveries: list[str]) -> None:
        recording.set()
        assert release.wait(5)
        recorded.extend(deliveries)

    queue = StepQueue(_ignore, _ignore)
    queue.finished = record
    queue.add(ISSUE, DELIVERY)
    queue.start(1)
    assert recording.wait(5)

    queue.stop()
    assert queue.drain(0) is False
    release.set()

    assert queue.drain(5) is True
    assert recorded == [DELIVERY]


def test_a_step_whose_delivery_cannot_be_recorded_does_not_stay_running() -> None:
    def fail(deliveries: list[str]) -> None:
        raise OSError("disk full")

    queue = StepQueue(_ignore, _ignore)
    queue.finished = fail
    queue.add(ISSUE, DELIVERY)

    with pytest.raises(OSError, match="disk full"):
        queue.run_next()

    assert queue.drain(0) is True


class SignalledServer:
    """Serves until `shutdown`, after sending serve the signal once its step runs."""

    started = threading.Event()
    signal_number = signal.SIGTERM

    def __init__(self, address: tuple[str, int], receiver: Receiver) -> None:
        self.receiver = receiver
        self.stopped = threading.Event()

    def __enter__(self) -> SignalledServer:
        return self

    def __exit__(self, *exception: object) -> None:
        return None

    def serve_forever(self) -> None:
        assert self.started.wait(5)
        signal.raise_signal(self.signal_number)
        assert self.stopped.wait(5)
        # A delivery after the signal is refused.
        body, signature = signed_body()
        assert self.receiver.deliver("issues", signature, body) == 503

    def shutdown(self) -> None:
        self.stopped.set()


@pytest.fixture
def serving(monkeypatch: pytest.MonkeyPatch, github: FakeGitHub) -> dict[str, Any]:
    """Run `serve` with one stored delivery whose step waits for `release`."""
    monkeypatch.setenv("WONKA_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(serve_command.sandbox, "remove_leftover_containers", list)
    monkeypatch.setattr(serve_command, "GitHub", lambda account: github)
    started, release = threading.Event(), threading.Event()
    SignalledServer.started = started
    monkeypatch.setattr(serve_command, "Server", SignalledServer)
    taken: list[int] = []

    def take(github: object, reference: IssueReference) -> None:
        started.set()
        assert release.wait(5)
        taken.append(reference.number)

    monkeypatch.setattr(serve_command, "step", take)
    DeliveryStore(settings.workspace_root()).add(DELIVERY, "issues", LABELLED)
    return {"release": release, "taken": taken}


@pytest.mark.parametrize("signal_number", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_lets_the_running_step_finish_and_exits_0(
    serving: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    signal_number: signal.Signals,
) -> None:
    monkeypatch.setattr(SignalledServer, "signal_number", signal_number)
    previous = signal.getsignal(signal_number)
    shutdown = SignalledServer.shutdown

    def shutdown_then_finish(self: SignalledServer) -> None:
        shutdown(self)
        serving["release"].set()

    monkeypatch.setattr(SignalledServer, "shutdown", shutdown_then_finish)

    assert cli.main(["serve"]) == 0

    assert serving["taken"] == [42]
    assert DeliveryStore(settings.workspace_root()).pending() == []
    assert signal.getsignal(signal_number) is previous


def test_a_step_still_running_at_the_limit_keeps_its_delivery(
    serving: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    waited: list[int] = []
    monkeypatch.setattr(
        serve_command, "serve_shutdown_seconds", lambda: waited.append(0) or 0
    )
    try:
        assert cli.main(["serve"]) == 0
        # The process would exit here; the step has not finished.
        [delivery] = DeliveryStore(settings.workspace_root()).pending()
    finally:
        serving["release"].set()

    assert waited == [0]
    assert delivery.id == DELIVERY
    assert (
        "WARNING Stopped with 1 steps still running; the deliveries they came from "
        "stay stored for the next start"
    ) in capsys.readouterr().out


def test_serve_gives_running_steps_a_minute_unless_set_otherwise() -> None:
    assert settings.serve_shutdown_seconds() == 60
    configure("[serve]\nshutdown_seconds = 20\n")
    assert settings.serve_shutdown_seconds() == 20


class StoppableServer:
    """Serves until `shutdown`, as the real server does."""

    def __init__(self, address: tuple[str, int], receiver: Receiver) -> None:
        self.stopped = threading.Event()

    def __enter__(self) -> StoppableServer:
        return self

    def __exit__(self, *exception: object) -> None:
        return None

    def serve_forever(self) -> None:
        assert self.stopped.wait(5)

    def shutdown(self) -> None:
        self.stopped.set()


def test_a_schema_upgraded_by_a_newer_wonka_stops_serve_with_1_keeping_the_delivery(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """systemd starts serve again on the new version, which routes it again."""
    monkeypatch.setenv("WONKA_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(serve_command.sandbox, "remove_leftover_containers", list)
    monkeypatch.setattr(serve_command, "GitHub", lambda account: github)
    monkeypatch.setattr(serve_command, "Server", StoppableServer)

    def take(github: object, reference: IssueReference) -> None:
        raise SchemaChangedError("wonka.db has schema version 2. Upgrade Wonka.")

    monkeypatch.setattr(serve_command, "step", take)
    DeliveryStore(settings.workspace_root()).add(DELIVERY, "issues", LABELLED)

    assert cli.main(["serve"]) == 1

    [delivery] = DeliveryStore(settings.workspace_root()).pending()
    assert delivery.id == DELIVERY
    output = capsys.readouterr()
    said = "wonka.db has schema version 2. Upgrade Wonka."
    assert f"WARNING Stopping: {said}" in stamped(output.out)
    assert stamped(output.err) == [f"ERROR {said}"]


def test_routing_that_finds_the_schema_upgraded_stops_serve(
    github: FakeGitHub, store: DeliveryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def route(*args: object) -> list[IssueReference]:
        raise SchemaChangedError("upgraded")

    router = Router(github, "wonka", "wonka/", None, lambda slug: [])  # type: ignore[arg-type]
    monkeypatch.setattr(Router, "route", route)
    receiver = Receiver(SECRET, router, StepQueue(_ignore, _ignore), store)
    body, signature = signed_body()
    receiver.deliver("issues", signature, body, DELIVERY)

    assert receiver.route_next() == "stopped"

    assert receiver.stopping.is_set()
    assert str(receiver.schema_error) == "upgraded"
    assert [delivery.id for delivery in store.pending()] == [DELIVERY]


def test_serve_s_log_gives_each_message_its_level_and_issue_once(
    serving: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def take(github: object, reference: IssueReference) -> None:
        print("Waiting for review.")
        SignalledServer.started.set()
        raise GitError("HTTP 502")

    monkeypatch.setattr(serve_command, "step", take)

    assert cli.main(["serve"]) == 0

    output = capsys.readouterr()
    assert stamped(output.err) == ["ERROR acme/widgets#42 The step failed: HTTP 502"]
    logged = stamped(output.out)
    assert logged[0] == "INFO Routing 1 stored deliveries again"
    assert sorted(logged[1:]) == [
        "INFO Listening on http://127.0.0.1:8080/webhook",
        "INFO Shutting down",
        "INFO acme/widgets issues: acme/widgets#42 queued",
        "INFO acme/widgets#42 Waiting for review.",
        "WARNING issues: refused: the server is shutting down",
    ]


def test_a_request_that_breaks_is_one_warning(
    receiver: Receiver, capsys: pytest.CaptureFixture[str]
) -> None:
    with Server(("127.0.0.1", 0), receiver) as server, stamped_output():
        try:
            raise BrokenPipeError("gone")
        except BrokenPipeError:
            server.handle_error(None, ("10.0.0.1", 5))

    output = capsys.readouterr()
    assert output.err == ""
    first, *rest = stamped(output.out)
    assert first == "WARNING Could not answer a request from 10.0.0.1:"
    assert rest[-1].strip() == "BrokenPipeError: gone"
    assert all(line.startswith("  ") for line in rest)

from __future__ import annotations

import http.client
import json
import socket
import subprocess
from http import HTTPStatus
from typing import Any

import pytest
from deliveries import (
    ISSUE,
    REPOSITORY,
    SECRET,
    STATUS,
    Steps,
    comment,
    deliver,
    serving,
    signature,
    waiting,
)
from fake_github import FakeGitHub
from helpers import FakePodman, configure, container, messages

from wonka import cli, settings
from wonka.git import GitHubHost, IssueReference
from wonka.serve import command as serve_command
from wonka.serve.command import Receiver
from wonka.serve.events import Router


def test_serve_without_the_secret_stops_before_listening(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("WONKA_WEBHOOK_SECRET", raising=False)

    def no_server(*args: object) -> None:
        raise AssertionError("serve listened")

    monkeypatch.setattr(serve_command, "Server", no_server)

    assert cli.main(["serve"]) == 1

    assert "WONKA_WEBHOOK_SECRET" in capsys.readouterr().err


def test_serve_with_too_few_workers_stops_before_listening(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("WONKA_WEBHOOK_SECRET", SECRET)
    configure("[serve]\nworkers = 0\n")

    def no_server(*args: object) -> None:
        raise AssertionError("serve listened")

    monkeypatch.setattr(serve_command, "Server", no_server)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["serve"])

    assert "[serve] needs `workers` as a positive integer" in capsys.readouterr().err


class StoppedServer:
    """A server that returns at once, since a test checks only what came first."""

    def __init__(self, address: tuple[str, int], receiver: object) -> None:
        self.address = address

    def __enter__(self) -> StoppedServer:
        return self

    def __exit__(self, *exception: object) -> None:
        return None

    def serve_forever(self) -> None:
        """Return before serving: this test looks only at the startup."""


def test_serve_removes_a_leftover_container_before_it_listens(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    monkeypatch.setenv("WONKA_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(serve_command, "Server", StoppedServer)
    fake_podman.containers = [container("abc", "acme/widgets/42")]

    assert cli.main(["serve"]) == 0

    assert fake_podman.listings == [["podman", "ps", "-a", "--format", "json"]]
    assert fake_podman.removed == ["abc"]
    assert messages(capsys.readouterr().out) == [
        "Removed leftover container abc of issue acme/widgets/42",
        "Listening on http://127.0.0.1:8080/webhook",
    ]


def test_serve_starts_when_podman_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WONKA_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(serve_command, "Server", StoppedServer)

    def missing(arguments: list[str], **kwargs: object) -> object:
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr(subprocess, "run", missing)

    assert cli.main(["serve"]) == 0


@pytest.mark.parametrize("sent", ["", signature(b"{}", "wrong")])
def test_a_delivery_without_the_right_signature_is_refused(
    receiver: Receiver, sent: str, capsys: pytest.CaptureFixture[str]
) -> None:
    body = json.dumps(
        {
            "repository": REPOSITORY,
            "action": "labeled",
            "label": {"name": "wonka"},
            "issue": {"number": 42},
        }
    ).encode()

    assert receiver.deliver("issues", sent, body) == HTTPStatus.UNAUTHORIZED

    assert waiting(receiver) == []
    assert capsys.readouterr().err == "issues: refused: missing or wrong signature\n"


def test_an_event_names_its_issue_on_the_configured_host(
    github: FakeGitHub,
) -> None:
    github.host = GitHubHost("https://ghe.example.com")
    router = Router(github, "wonka", "wonka/", None, lambda slug: [])  # type: ignore[arg-type]

    [reference] = router.route(
        "issues",
        {
            "repository": REPOSITORY,
            "action": "labeled",
            "label": {"name": "wonka"},
            "issue": {"number": 42},
        },
    )

    assert reference.url == "https://ghe.example.com/acme/widgets/issues/42"
    assert reference.clone_url == "https://ghe.example.com/acme/widgets.git"


def test_a_labelled_issue_is_queued_and_answered_before_its_step(
    receiver: Receiver, steps: Steps, capsys: pytest.CaptureFixture[str]
) -> None:
    outcome = deliver(
        receiver,
        "issues",
        {"action": "labeled", "label": {"name": "wonka"}, "issue": {"number": 42}},
    )

    assert outcome == "acme/widgets#42 queued"
    assert steps.taken == []
    assert waiting(receiver) == [42]
    assert capsys.readouterr().err == "issues: acme/widgets#42 queued\n"
    receiver.queue.run_next()
    assert steps.taken == [ISSUE]


@pytest.mark.parametrize(
    ("event", "payload", "queued"),
    [
        (
            "issues",
            {"action": "labeled", "label": {"name": "bug"}, "issue": {"number": 42}},
            [],
        ),
        (
            "issue_comment",
            {
                "action": "created",
                "issue": {"number": 42, "labels": [{"name": "wonka"}]},
            },
            [42],
        ),
        (
            "issue_comment",
            {"action": "edited", "issue": {"number": 43, "labels": [{"name": "bug"}]}},
            [],
        ),
        (
            "issue_comment",
            {
                "action": "deleted",
                "issue": {"number": 42, "labels": [{"name": "wonka"}]},
            },
            [],
        ),
        (
            "issue_comment",
            {"action": "created", "issue": {"number": 7, "pull_request": {}}},
            [42],
        ),
        (
            "issue_comment",
            {"action": "created", "issue": {"number": 8, "pull_request": {}}},
            [],
        ),
        (
            "pull_request_review",
            {"action": "submitted", "pull_request": {"head": {"ref": "wonka/42-x"}}},
            [42],
        ),
        (
            "pull_request_review_comment",
            {"action": "created", "pull_request": {"head": {"ref": "wonka/42-x"}}},
            [42],
        ),
        (
            "pull_request_review_comment",
            {"action": "created", "pull_request": {"head": {"ref": "feature/9"}}},
            [],
        ),
        (
            "pull_request",
            {"action": "closed", "pull_request": {"head": {"ref": "wonka/42-x"}}},
            [42],
        ),
        (
            "pull_request",
            {"action": "closed", "pull_request": {"head": {"ref": "feature/9"}}},
            [],
        ),
        (
            "pull_request",
            {"action": "reopened", "pull_request": {"head": {"ref": "wonka/42-x"}}},
            [],
        ),
        (
            "pull_request",
            {
                "action": "synchronize",
                "pull_request": {"head": {"ref": "wonka/42-x"}},
                "sender": {"login": "alice", "type": "User"},
            },
            [42],
        ),
        (
            "pull_request",
            {
                "action": "synchronize",
                "pull_request": {"head": {"ref": "wonka/42-x"}},
                "sender": {"login": "wonka-app[bot]", "type": "Bot"},
            },
            [],
        ),
        (
            "pull_request",
            {
                "action": "synchronize",
                "pull_request": {"head": {"ref": "feature/9"}},
                "sender": {"login": "alice", "type": "User"},
            },
            [],
        ),
        (
            "check_suite",
            {
                "action": "completed",
                "check_suite": {
                    "head_sha": "abc",
                    "pull_requests": [{"head": {"ref": "wonka/42-x", "sha": "abc"}}],
                },
            },
            [42],
        ),
        (
            "check_suite",
            {
                "action": "completed",
                "check_suite": {
                    "head_sha": "abc",
                    "pull_requests": [{"head": {"ref": "wonka/42-x", "sha": "old"}}],
                },
            },
            [],
        ),
        (
            "status",
            {
                "state": "success",
                "branches": [{"name": "wonka/42-x"}],
            },
            [42],
        ),
        (
            "status",
            {
                "state": "pending",
                "branches": [{"name": "wonka/42-x"}],
            },
            [],
        ),
        (
            "status",
            {
                "state": "failure",
                "branches": [{"name": "feature/9"}],
            },
            [],
        ),
        ("push", {"ref": "refs/heads/main"}, [42]),
        ("push", {"ref": "refs/heads/wonka/42-x"}, []),
        ("ping", {"zen": "Keep it simple."}, []),
    ],
)
def test_events_queue_the_issues_they_concern(
    receiver: Receiver, event: str, payload: dict[str, Any], queued: list[int]
) -> None:
    outcome = deliver(receiver, event, payload)

    assert (outcome == "no step") == (not queued)
    assert waiting(receiver) == queued


def test_a_push_to_the_base_branch_is_the_one_that_counts(
    receiver: Receiver,
) -> None:
    router = receiver.router
    receiver.router = Router(
        router.github, "wonka", "wonka/", "develop", router.in_review
    )

    assert deliver(receiver, "push", {"ref": "refs/heads/main"}) == "no step"
    assert deliver(receiver, "push", {"ref": "refs/heads/develop"}) == (
        "acme/widgets#42 queued"
    )


def test_deliveries_for_a_waiting_or_running_issue_add_one_more_step(
    receiver: Receiver, steps: Steps, capsys: pytest.CaptureFixture[str]
) -> None:
    labelled = {
        "action": "labeled",
        "label": {"name": "wonka"},
        "issue": {"number": 42},
    }
    for _ in range(3):
        deliver(receiver, "issues", labelled)

    assert waiting(receiver) == [42]
    assert capsys.readouterr().err.splitlines() == [
        "issues: acme/widgets#42 queued",
        "issues: acme/widgets#42 already waiting",
        "issues: acme/widgets#42 already waiting",
    ]

    def during_the_step(reference: IssueReference) -> None:
        for _ in range(3):
            deliver(receiver, "issues", labelled)
        steps(reference)

    receiver.queue.take = during_the_step
    receiver.queue.run_next()

    assert waiting(receiver) == [42]
    receiver.queue.take = steps
    receiver.queue.run_next()
    assert steps.taken == [ISSUE, ISSUE]
    assert waiting(receiver) == []


def test_a_failed_step_is_reported_and_the_next_one_runs(
    receiver: Receiver, steps: Steps, capsys: pytest.CaptureFixture[str]
) -> None:
    steps.failing = {42}
    deliver(
        receiver,
        "issue_comment",
        comment(42, "wonka"),
    )
    deliver(
        receiver,
        "issue_comment",
        {"action": "created", "issue": {"number": 7, "pull_request": {}}},
    )
    deliver(
        receiver,
        "issue_comment",
        comment(43, "wonka"),
    )
    capsys.readouterr()

    receiver.queue.run_next()
    receiver.queue.run_next()

    assert "acme/widgets/issues/42: The step failed: the model is down" in (
        capsys.readouterr().err
    )
    assert [reference.number for reference in steps.taken] == [42, 43]


class FailingRouter(Router):
    """Fails to route a status event with an error routing does not expect."""

    def route(self, event: str, payload: dict[str, Any]) -> list[IssueReference]:
        if event == "status":
            raise RuntimeError("unexpected")
        return super().route(event, payload)


def test_a_delivery_that_fails_to_route_is_dropped_and_the_next_one_routes(
    receiver: Receiver,
) -> None:
    router = receiver.router
    receiver.router = FailingRouter(
        router.github, "wonka", "wonka/", None, router.in_review
    )

    assert deliver(receiver, "status", {"state": "success"}, STATUS) == (
        f"dropped delivery {STATUS}: not routed: unexpected"
    )
    assert deliver(receiver, "issue_comment", comment(42, "wonka")) == (
        "acme/widgets#42 queued"
    )
    assert waiting(receiver) == [42]
    assert [delivery.event for delivery in receiver.store.pending()] == [
        "issue_comment"
    ]


def test_deliveries_are_routed_in_the_order_they_came(
    receiver: Receiver, capsys: pytest.CaptureFixture[str]
) -> None:
    for number in (43, 42, 44):
        body = json.dumps({"repository": REPOSITORY, **comment(number, "wonka")})
        receiver.deliver("issue_comment", signature(body.encode()), body.encode())
    assert capsys.readouterr().err == ""

    for _ in range(3):
        receiver.route_next()

    assert waiting(receiver) == [43, 42, 44]
    assert capsys.readouterr().err.splitlines() == [
        "issue_comment: acme/widgets#43 queued",
        "issue_comment: acme/widgets#42 queued",
        "issue_comment: acme/widgets#44 queued",
    ]


def test_the_server_answers_a_signed_delivery_on_the_loopback(
    receiver: Receiver,
) -> None:
    body = json.dumps(
        {
            "repository": REPOSITORY,
            "action": "labeled",
            "label": {"name": "wonka"},
            "issue": {"number": 42},
        }
    ).encode()
    with serving(receiver) as server:
        port = server.server_address[1]
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request(
                "POST",
                "/webhook",
                body,
                {"X-GitHub-Event": "issues", "X-Hub-Signature-256": signature(body)},
            )
            assert connection.getresponse().status == 202
        finally:
            connection.close()

    assert waiting(receiver) == []
    receiver.route_next()
    assert waiting(receiver) == [42]


def _answer(port: int, request: bytes) -> bytes:
    """Send bytes, leave the connection open, and return all the server answers."""
    with socket.create_connection(("127.0.0.1", port), timeout=5) as connection:
        connection.sendall(request)
        answer = b""
        while part := connection.recv(1024):
            answer += part
        return answer


def _status(answer: bytes) -> int:
    return int(answer.split()[1])


@pytest.mark.parametrize(
    "length",
    [
        None,
        "",
        "-1",
        "+5",
        "1_0",
        "five",
        "\u0665",
        "5, 5",
        str(serve_command.MAX_BODY_BYTES + 1),
        "9" * 5000,
    ],
)
def test_a_body_without_a_length_within_the_limit_is_refused_unread(
    receiver: Receiver, length: str | None
) -> None:
    header = "" if length is None else f"Content-Length: {length}\r\n"
    request = f"POST /webhook HTTP/1.1\r\nHost: localhost\r\n{header}\r\n"
    with serving(receiver) as server:
        answer = _answer(server.server_address[1], request.encode())

    assert _status(answer) == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert waiting(receiver) == []


def test_another_path_is_not_found_whatever_its_length(receiver: Receiver) -> None:
    request = b"POST /other HTTP/1.1\r\nContent-Length: -1\r\n\r\n"
    with serving(receiver) as server:
        answer = _answer(server.server_address[1], request)

    assert _status(answer) == HTTPStatus.NOT_FOUND


def test_a_body_exactly_at_the_limit_is_read(
    receiver: Receiver, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = json.dumps({"repository": REPOSITORY, **comment(42, "wonka")}).encode()
    head = (
        "POST /webhook HTTP/1.1\r\nX-GitHub-Event: issue_comment\r\n"
        f"X-Hub-Signature-256: {signature(body)}\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    ).encode()
    with serving(receiver) as server:
        port = server.server_address[1]
        monkeypatch.setattr(serve_command, "MAX_BODY_BYTES", len(body) - 1)
        assert _status(_answer(port, head)) == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
        monkeypatch.setattr(serve_command, "MAX_BODY_BYTES", len(body))
        assert _status(_answer(port, head + body)) == HTTPStatus.ACCEPTED

    receiver.route_next()
    assert waiting(receiver) == [42]


@pytest.mark.parametrize(
    "sent",
    [
        b"",
        b"POST /webhook HTTP/1.1\r\nHost: loc",
        b"POST /webhook HTTP/1.1\r\nContent-Length: 9\r\n\r\n{",
    ],
    ids=["nothing", "part of the headers", "part of the body"],
)
def test_a_connection_that_goes_silent_is_closed_unanswered(
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    sent: bytes,
) -> None:
    with serving(receiver) as server:
        handler = server.RequestHandlerClass
        assert vars(handler).get("timeout") == serve_command.IDLE_TIMEOUT_SECONDS
        monkeypatch.setattr(handler, "timeout", 0.1)

        assert _answer(server.server_address[1], sent) == b""

    assert capsys.readouterr().err == ""
    assert waiting(receiver) == []


def test_the_listening_address_comes_from_the_file() -> None:
    assert settings.serve_address() == ("127.0.0.1", 8080)
    configure('[serve]\naddress = "10.0.0.5:9000"\n')
    assert settings.serve_address() == ("10.0.0.5", 9000)


def test_serve_works_on_two_issues_at_once_unless_set_otherwise() -> None:
    assert settings.serve_workers() == 2
    configure("[serve]\nworkers = 1\n")
    assert settings.serve_workers() == 1

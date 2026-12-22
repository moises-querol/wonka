from __future__ import annotations

import http.client
import json
import subprocess
from http import HTTPStatus
from typing import Any

import pytest
from deliveries import (
    ISSUE,
    LABELLED,
    PUSH,
    REPOSITORY,
    SECRET,
    STATUS,
    Steps,
    Unreachable,
    comment,
    deliver,
    serving,
    signature,
    waiting,
)
from fake_github import FakeGitHub
from helpers import FakePodman, configure, container, messages

from wonka import cli, settings
from wonka.git import GitError, GitHubHost, IssueReference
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


def test_an_unreadable_payload_is_refused(receiver: Receiver) -> None:
    body = b"not json"

    assert receiver.deliver("issues", signature(body), body) == 400
    assert receiver.deliveries.empty()
    assert waiting(receiver) == []


def test_a_delivery_is_answered_before_it_is_routed(
    receiver: Receiver, capsys: pytest.CaptureFixture[str]
) -> None:
    receiver.router = Unreachable()  # type: ignore[assignment]
    body = json.dumps({"repository": REPOSITORY, "ref": "refs/heads/main"}).encode()

    assert receiver.deliver("push", signature(body), body) == HTTPStatus.ACCEPTED

    assert receiver.deliveries.qsize() == 1
    assert waiting(receiver) == []
    assert capsys.readouterr().err == ""


class FailingRouter(Router):
    """Fails to route some events, as a GitHub that is down would."""

    def route(self, event: str, payload: dict[str, Any]) -> list[IssueReference]:
        if event == "push":
            raise GitError("gh failed: HTTP 502")
        if event == "status":
            raise RuntimeError("unexpected")
        return super().route(event, payload)


def test_a_delivery_that_fails_to_route_is_printed_and_the_next_one_routes(
    receiver: Receiver, capsys: pytest.CaptureFixture[str]
) -> None:
    router = receiver.router
    receiver.router = FailingRouter(
        router.github, "wonka", "wonka/", None, router.in_review
    )

    assert deliver(receiver, "push", {"ref": "refs/heads/main"}, PUSH) == (
        f"dropped delivery {PUSH} after 5 attempts: gh failed: HTTP 502"
    )
    assert deliver(receiver, "status", {"state": "success"}, STATUS) == (
        f"dropped delivery {STATUS}: not routed: unexpected"
    )
    assert (
        deliver(
            receiver,
            "issues",
            {"action": "labeled", "label": {"name": "wonka"}},
            LABELLED,
        )
        == f"dropped delivery {LABELLED}: unreadable payload ('issue')"
    )
    assert deliver(receiver, "issue_comment", comment(42, "wonka")) == (
        "acme/widgets#42 queued"
    )
    assert waiting(receiver) == [42]
    assert capsys.readouterr().err.splitlines()[0] == (
        f"push: delivery {PUSH} not routed, trying again in 2s: gh failed: HTTP 502"
    )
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


def test_the_listening_address_comes_from_the_file() -> None:
    assert settings.serve_address() == ("127.0.0.1", 8080)
    configure('[serve]\naddress = "10.0.0.5:9000"\n')
    assert settings.serve_address() == ("10.0.0.5", 9000)


def test_serve_works_on_two_issues_at_once_unless_set_otherwise() -> None:
    assert settings.serve_workers() == 2
    configure("[serve]\nworkers = 1\n")
    assert settings.serve_workers() == 1

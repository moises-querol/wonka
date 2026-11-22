from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import subprocess
import threading
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    PLAN,
    FakeGitHub,
    FakePodman,
    configure,
    container,
    printed,
    publish_first,
    read_log,
    spent,
    spent_error,
    verdict,
    writes,
)

from wonka import cli, settings
from wonka.git import (
    Comment,
    GitError,
    GitHubHost,
    IssueReference,
    LabelledIssue,
    PullRequest,
)
from wonka.serve import command as serve_command
from wonka.serve.command import Receiver, Server, StepQueue
from wonka.serve.events import Router
from wonka.serve.store import DeliveryStore
from wonka.work import credit as work_credit
from wonka.work.command import commands_step, step
from wonka.workspace.issue import IssueWorkspace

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
    assert printed(capsys.readouterr().out) == [
        "Removed leftover container abc of issue acme/widgets/42"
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

    assert "acme/widgets/issues/42: the step failed: the model is down" in (
        capsys.readouterr().err
    )
    assert [reference.number for reference in steps.taken] == [42, 43]


def test_an_unreadable_payload_is_refused(receiver: Receiver) -> None:
    body = b"not json"

    assert receiver.deliver("issues", signature(body), body) == 400
    assert receiver.deliveries.empty()
    assert waiting(receiver) == []


class Unreachable:
    """A router that fails the test if the request thread routes a delivery."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"the request thread used the router's {name}")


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
    server = Server(("127.0.0.1", 0), receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    body = json.dumps(
        {
            "repository": REPOSITORY,
            "action": "labeled",
            "label": {"name": "wonka"},
            "issue": {"number": 42},
        }
    ).encode()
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
        server.shutdown()
        server.server_close()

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


class Overlaps:
    """Takes steps that each wait a moment, and counts how many ran at once."""

    def __init__(self, hold: float = 0.2) -> None:
        self.hold = hold
        self.lock = threading.Lock()
        self.running: list[IssueReference] = []
        self.most = 0
        self.taken: list[IssueReference] = []
        self.overlapped: list[IssueReference] = []
        self.done = threading.Semaphore(0)

    def __call__(self, reference: IssueReference) -> None:
        with self.lock:
            if reference in self.running:
                self.overlapped.append(reference)
            self.running.append(reference)
            self.taken.append(reference)
            self.most = max(self.most, len(self.running))
        threading.Event().wait(self.hold)
        with self.lock:
            self.running.remove(reference)
        self.done.release()

    def wait(self, count: int) -> None:
        for _ in range(count):
            assert self.done.acquire(timeout=5)


@pytest.mark.parametrize(("workers", "most"), [(2, 2), (1, 1)])
def test_workers_take_the_steps_of_different_issues_at_once(
    workers: int, most: int
) -> None:
    overlaps = Overlaps()
    queue = StepQueue(overlaps, _ignore)
    queue.add(ISSUE)
    queue.add(IssueReference("acme", "gadgets", 7))

    queue.start(workers)
    overlaps.wait(2)

    assert overlaps.most == most


def test_two_steps_of_one_issue_never_run_at_once() -> None:
    overlaps = Overlaps()
    other = IssueReference("acme", "widgets", 43)

    def take(reference: IssueReference) -> None:
        if reference == ISSUE and overlaps.taken.count(ISSUE) == 0:
            # A delivery while the step runs queues one more, never two.
            assert queue.add(ISSUE) is True
            assert queue.add(ISSUE) is False
        overlaps(reference)

    queue = StepQueue(take, _ignore)
    queue.add(ISSUE)
    queue.start(3)
    while not queue.running:
        threading.Event().wait(0.01)
    queue.add(other)
    overlaps.wait(3)

    assert overlaps.overlapped == []
    assert overlaps.taken.count(ISSUE) == 2
    assert overlaps.most == 2


def test_a_cancel_goes_before_waiting_steps_and_after_its_own_step() -> None:
    order: list[str] = []
    started = threading.Event()
    release = threading.Event()
    finished = threading.Semaphore(0)
    other = IssueReference("acme", "widgets", 43)

    def take(reference: IssueReference) -> None:
        if reference == ISSUE:
            started.set()
            assert release.wait(5)
        order.append(f"step {reference.number}")
        finished.release()

    def acknowledge(reference: IssueReference) -> None:
        order.append(f"commands {reference.number}")
        finished.release()

    queue = StepQueue(take, acknowledge)
    queue.add(ISSUE)
    queue.start(1)
    assert started.wait(5)
    queue.add(ISSUE)
    queue.add(other)
    queue.cancel(ISSUE)
    assert queue.waiting == [other]
    release.set()
    for _ in range(3):
        assert finished.acquire(timeout=5)

    assert order == ["step 42", "commands 42", "step 43"]


def test_a_queued_step_is_the_step_work_takes(
    planned_issue: str,
    github: FakeGitHub,
    agent_runs: Any,
    suite_results: Any,
) -> None:
    configure("[github]\n")
    github.issue_labels[42] = {"wonka"}
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]
    queue = StepQueue(lambda reference: step(github, reference), _ignore)  # type: ignore[arg-type]
    queue.add(ISSUE)

    queue.run_next()

    assert len(github.created) == 1
    assert "<!-- wonka:status -->" in github.status()


def test_a_spent_balance_pauses_serve_steps_until_it_is_topped_up(
    planned_issue: str,
    github: FakeGitHub,
    agent_runs: Any,
    suite_results: Any,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[github]\n")
    github.issue_labels[42] = {"wonka"}
    agent_runs.script = [lambda tools: PLAN, spent, writes("feature.py"), verdict()]
    queue = StepQueue(
        lambda reference: step(github, reference),  # type: ignore[arg-type]
        lambda reference: commands_step(github, reference),  # type: ignore[arg-type]
    )
    queue.add(ISSUE)
    queue.run_next()
    assert "the step failed" in capsys.readouterr().err
    agent_runs.model.probe_outcome = spent_error()
    lookups = len(github.blocking_lookups)

    queue.add(ISSUE)
    queue.run_next()
    queue.cancel(ISSUE)
    queue.run_next()

    assert capsys.readouterr().out.count("Paused: the provider account of") == 2
    workspace = IssueWorkspace.for_issue(tmp_path / "workspace", ISSUE)
    log = workspace.read_log()
    assert log is not None
    assert [run["outcome"] for run in log["runs"]] == ["out_of_credit"]
    assert len(github.blocking_lookups) == lookups
    assert (tmp_path / "workspace" / work_credit.OUTAGE_FILE).is_file()

    agent_runs.model.probe_outcome = "tool_call"
    queue.add(ISSUE)
    queue.run_next()

    assert len(github.created) == 1
    assert not (tmp_path / "workspace" / work_credit.OUTAGE_FILE).exists()


def test_step_skips_an_issue_without_the_label(
    planned_issue: str,
    github: FakeGitHub,
    agent_runs: Any,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert step(github, ISSUE) is False  # type: ignore[arg-type]

    assert agent_runs.requests == []
    assert github.created == []
    assert printed(capsys.readouterr().out) == [
        f"Issue {ISSUE.url}",
        "Skipped: the issue has no 'wonka' label.",
    ]


@pytest.mark.parametrize("association", ["OWNER", "NONE"])
def test_cancel_removes_waiting_work_and_acknowledges_the_hold(
    receiver: Receiver,
    github: FakeGitHub,
    agent_runs: Any,
    planned_issue: str,
    suite_results: Any,
    association: str,
) -> None:
    github.issue_labels[42] = {"wonka"}
    receiver.queue = StepQueue(
        lambda reference: step(github, reference),  # type: ignore[arg-type]
        lambda reference: commands_step(github, reference),  # type: ignore[arg-type]
    )
    receiver.queue.add(ISSUE)
    github.on_issue = [
        Comment(101, "conversation", "maintainer", association, "/wonka cancel", "t")
    ]
    payload = {
        **comment(42, "wonka"),
        "comment": {"id": 101, "author_association": "OWNER"},
    }
    outcome = deliver(receiver, "issue_comment", payload)
    if association == "NONE":
        assert outcome == "acme/widgets#42 already waiting"
        assert waiting(receiver) == [42]
        assert receiver.queue.controls == []
        return
    assert outcome == "acme/widgets#42 cancelled"
    assert waiting(receiver) == []
    assert receiver.queue.controls == [ISSUE]
    receiver.queue.run_next()
    assert agent_runs.requests == []
    log = IssueWorkspace.for_issue(settings.workspace_root(), ISSUE).read_log()
    assert log is not None
    assert log.get("cancelled") is True
    assert [(e["id"], e["outcome"]) for e in log.get("commands", [])] == [(101, "done")]
    assert "Cancelled by `/wonka cancel`" in github.status()

    # A repeated delivery must not remove work queued by a later resume.
    github.on_issue.append(
        Comment(102, "conversation", "maintainer", "OWNER", "/wonka apply", "t")
    )
    assert (
        deliver(
            receiver, "issue_comment", {**comment(42, "wonka"), "comment": {"id": 102}}
        )
        == "acme/widgets#42 queued"
    )
    assert deliver(receiver, "issue_comment", payload) == (
        "acme/widgets#42 already waiting"
    )
    assert waiting(receiver) == [42]
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]
    receiver.queue.run_next()
    log = IssueWorkspace.for_issue(settings.workspace_root(), ISSUE).read_log()
    assert log is not None
    assert log.get("cancelled") is False
    assert len(github.created) == 1


def test_cancel_on_an_issue_without_the_label_is_still_acknowledged(
    receiver: Receiver,
    github: FakeGitHub,
    agent_runs: Any,
) -> None:
    # The delivery names the label it had, but it was taken off before the
    # commands ran: the hold is still recorded.
    github.issue_labels[42] = set()
    receiver.queue = StepQueue(
        lambda reference: step(github, reference),  # type: ignore[arg-type]
        lambda reference: commands_step(github, reference),  # type: ignore[arg-type]
    )
    receiver.queue.add(ISSUE)
    github.on_issue = [
        Comment(101, "conversation", "maintainer", "OWNER", "/wonka cancel", "t")
    ]
    payload = {
        **comment(42, "wonka"),
        "comment": {"id": 101, "author_association": "OWNER"},
    }

    assert deliver(receiver, "issue_comment", payload) == "acme/widgets#42 cancelled"

    assert waiting(receiver) == []
    assert receiver.queue.controls == [ISSUE]
    receiver.queue.run_next()
    assert agent_runs.requests == []
    log = IssueWorkspace.for_issue(settings.workspace_root(), ISSUE).read_log()
    assert log is not None
    assert log.get("cancelled") is True
    assert [(e["id"], e["outcome"]) for e in log.get("commands", [])] == [(101, "done")]
    assert "Cancelled by `/wonka cancel`" in github.status()


def test_cancel_in_a_pr_conversation_removes_waiting_work(
    receiver: Receiver, plan: Path, agent_runs: Any, github: FakeGitHub
) -> None:
    github.issue_labels[42] = {"wonka"}
    publish_first(plan, agent_runs)
    receiver.queue = StepQueue(
        lambda reference: step(github, reference),  # type: ignore[arg-type]
        lambda reference: commands_step(github, reference),  # type: ignore[arg-type]
    )
    receiver.queue.add(ISSUE)
    github.on_pull_request = [
        Comment(101, "conversation", "maintainer", "OWNER", "/wonka cancel", "t")
    ]
    assert (
        deliver(
            receiver,
            "issue_comment",
            {
                "action": "created",
                "issue": {"number": 7, "pull_request": {}},
                "comment": {"id": 101},
            },
        )
        == "acme/widgets#42 cancelled"
    )
    assert waiting(receiver) == []
    receiver.queue.run_next()
    assert agent_runs.requests == []
    log = read_log(plan)
    assert log["cancelled"] is True
    assert [(e["id"], e["outcome"]) for e in log["commands"]] == [(101, "done")]


def test_cancel_supersedes_a_plan_that_has_not_started(
    receiver: Receiver, github: FakeGitHub, agent_runs: Any
) -> None:
    github.issue_labels[42] = {"wonka"}
    receiver.queue = StepQueue(
        lambda reference: step(github, reference),  # type: ignore[arg-type]
        lambda reference: commands_step(github, reference),  # type: ignore[arg-type]
    )
    receiver.queue.add(ISSUE)
    github.on_issue = [
        Comment(101, "conversation", "maintainer", "OWNER", "/wonka plan", "t"),
        Comment(102, "conversation", "maintainer", "OWNER", "/wonka cancel", "t"),
    ]
    deliver(receiver, "issue_comment", {**comment(42, "wonka"), "comment": {"id": 102}})
    assert waiting(receiver) == []
    receiver.queue.run_next()
    assert agent_runs.requests == []
    log = IssueWorkspace.for_issue(settings.workspace_root(), ISSUE).read_log()
    assert log is not None
    assert log.get("cancelled") is True
    assert [entry["outcome"] for entry in log.get("commands", [])] == [
        "refused",
        "done",
    ]

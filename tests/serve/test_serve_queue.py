from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from deliveries import ISSUE, _ignore, comment, deliver, waiting
from fake_github import FakeGitHub
from helpers import (
    PLAN,
    configure,
    printed,
    publish_first,
    read_log,
    spent,
    spent_error,
    verdict,
    writes,
)

from wonka import settings
from wonka.git import Comment, IssueReference
from wonka.serve.command import Receiver, StepQueue
from wonka.work import credit as work_credit
from wonka.work.command import commands_step, step
from wonka.workspace.issue import IssueWorkspace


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

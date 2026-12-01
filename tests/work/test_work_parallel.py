from __future__ import annotations

import threading

import pytest
from fake_github import FakeGitHub
from helpers import FakeAgentRuns, StoredPlan, printed, steps
from langchain_core.exceptions import ModelAuthenticationError

from wonka import cli
from wonka.git import (
    GitError,
    IssueReference,
    LabelledIssue,
)
from wonka.store import SchemaChangedError
from wonka.work import command as work_command

ISSUE = IssueReference("acme", "widgets", 42)


class Overlaps:
    """Takes steps that each wait a moment, and counts how many ran at once."""

    def __init__(self, hold: float = 0.2) -> None:
        self.hold = hold
        self.lock = threading.Lock()
        self.running: list[IssueReference] = []
        self.most = 0
        self.taken: list[IssueReference] = []
        self.overlapped: list[IssueReference] = []

    def __call__(self, github: FakeGitHub, reference: IssueReference) -> int:
        with self.lock:
            if reference in self.running:
                self.overlapped.append(reference)
            self.running.append(reference)
            self.taken.append(reference)
            self.most = max(self.most, len(self.running))
        threading.Event().wait(self.hold)
        with self.lock:
            self.running.remove(reference)
        return 0


def test_work_acts_on_issues_in_parallel(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    overlaps = Overlaps()
    monkeypatch.setattr(work_command, "_work_on", overlaps)

    assert cli.main(["work", "acme/widgets", "--workers", "2"]) == 0

    assert overlaps.most == 2
    assert overlaps.overlapped == []
    assert sorted(overlaps.taken, key=lambda reference: reference.number) == [
        ISSUE,
        later,
    ]


def test_work_defaults_to_one_issue_at_a_time(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    overlaps = Overlaps(hold=0.05)
    monkeypatch.setattr(work_command, "_work_on", overlaps)

    assert cli.main(["work", "acme/widgets"]) == 0

    assert overlaps.most == 1
    assert overlaps.taken == [ISSUE, later]


def test_a_failed_issue_does_not_stop_the_others(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    taken: list[IssueReference] = []

    def work_on(github: FakeGitHub, reference: IssueReference) -> int:
        taken.append(reference)
        if reference == ISSUE:
            raise GitError("gh failed: HTTP 404")
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert cli.main(["work", "acme/widgets", "--workers", "2"]) == 1

    assert sorted(taken, key=lambda reference: reference.number) == [ISSUE, later]
    assert "HTTP 404" in capsys.readouterr().err


def test_a_fatal_failure_stops_further_issues(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    agent_runs.error = ModelAuthenticationError("bad key")

    with pytest.raises(SystemExit) as stopped:
        cli.main(["work", "acme/widgets", "--workers", "1"])

    assert stopped.value.code == 2
    output = capsys.readouterr()
    assert "rejected the API key" in output.err
    assert printed(output.out) == [f"Issue {ISSUE.url}"]


def test_a_schema_upgraded_by_a_newer_wonka_stops_the_pass(
    labelled: StoredPlan,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The pass takes no further issue and exits 1, to run again upgraded."""
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    taken: list[IssueReference] = []

    def work_on(github: FakeGitHub, reference: IssueReference) -> int:
        taken.append(reference)
        raise SchemaChangedError("wonka.db has schema version 2. Upgrade Wonka.")

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert cli.main(["work", "acme/widgets", "--workers", "1"]) == 1

    assert taken == [ISSUE]
    assert "error: wonka.db has schema version 2" in capsys.readouterr().err


@pytest.mark.parametrize("workers", ["0", "x"])
def test_workers_rejects_a_non_positive_integer(
    workers: str,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def unexpected(*args: object) -> None:
        raise AssertionError("work built a GitHub client")

    monkeypatch.setattr(work_command, "GitHub", unexpected)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["work", "--workers", workers])

    assert "--workers" in capsys.readouterr().err
    assert github.listed == []


def test_work_prefixes_output_when_parallel(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    monkeypatch.setattr(work_command, "_work_on", lambda github, reference: 0)
    # Startup's own podman listing is logged before any issue, without a prefix.
    monkeypatch.setattr(work_command.sandbox, "remove_leftover_containers", lambda: 0)

    assert cli.main(["work", "acme/widgets", "--workers", "2", "--debug"]) == 0

    output = capsys.readouterr().out
    printed_lines = printed(output)
    assert sorted(printed_lines) == [
        f"acme/widgets#42: Issue {ISSUE.url}",
        f"acme/widgets#43: Issue {later.url}",
    ]
    logged = steps(output)
    assert "acme/widgets#42: issue #42: open blockers: []" in logged
    assert "acme/widgets#43: issue #43: open blockers: []" in logged
    for line in [*printed_lines, *logged]:
        assert line.startswith(("acme/widgets#42:", "acme/widgets#43:"))

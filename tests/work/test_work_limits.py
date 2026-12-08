from __future__ import annotations

import threading
from typing import cast

import pytest
from fake_github import FakeGitHub
from helpers import (
    PLAN,
    PULL_REQUEST_URL,
    FakeAgentRuns,
    StoredPlan,
    configure,
    printed,
    publish_first,
    verdict,
    writes,
)

from wonka import cli, settings
from wonka.git import (
    GitHub,
    IssueReference,
    LabelledIssue,
    PullRequest,
)
from wonka.work import command as work_command
from wonka.work import in_review as in_review_module

ISSUE = IssueReference("acme", "widgets", 42)


WAITING = (
    "Waiting: 1 of Wonka's pull requests are open in acme/widgets, as many as "
    "[github] max_open_pull_requests allows."
)


def test_work_starts_no_issue_while_the_open_pull_requests_are_at_the_limit(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("max_open_pull_requests = 1\n")
    github.open_pull_requests = [
        PullRequest(5, "https://github.com/acme/widgets/pull/5", branch="other"),
        PullRequest(6, "https://github.com/acme/widgets/pull/6", branch="wonka/9-x"),
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert not labelled.exists()
    assert printed(capsys.readouterr().out) == [f"Issue {ISSUE.url}", WAITING]


def test_yolo_needs_drafts_until_green(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\ndraft = "always"\n')

    def unexpected(*args: object) -> None:
        raise AssertionError("work built a GitHub client")

    monkeypatch.setattr(work_command, "GitHub", unexpected)

    assert cli.main(["work", "acme/widgets", "--yolo"]) == 1

    assert 'draft = "until-green"' in capsys.readouterr().err
    assert github.listed == []


def test_yolo_starts_issues_past_the_open_pull_request_limit(
    labelled: StoredPlan,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("max_open_pull_requests = 1\n")
    github.open_pull_requests = [
        PullRequest(6, "https://github.com/acme/widgets/pull/6", branch="wonka/9-x"),
    ]
    merging: list[str] = []

    def work_on(github: object, reference: IssueReference) -> int:
        merging.append(settings.auto_merge())
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert cli.main(["work", "acme/widgets", "--yolo"]) == 0

    assert merging == ["yolo"]
    assert WAITING not in capsys.readouterr().out
    assert settings.auto_merge() == "never"


@pytest.mark.parametrize(
    ("cpus", "arguments", "workers"),
    [
        (3, [], 3),
        (64, [], 4),
        (64, ["--workers", "2"], 2),
        (3, ["--workers", "16"], 16),
    ],
)
def test_yolo_takes_one_issue_per_cpu_up_to_4_unless_workers_is_given(
    cpus: int,
    arguments: list[str],
    workers: int,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    github.labelled = [LabelledIssue(ISSUE)]
    taken: list[int] = []
    set_workers = work_command.podman.set_workers

    def recording(count: int) -> object:
        taken.append(count)
        return set_workers(count)

    monkeypatch.setattr(work_command.os, "cpu_count", lambda: cpus)
    monkeypatch.setattr(work_command.podman, "set_workers", recording)
    monkeypatch.setattr(work_command, "_work_on", lambda github, reference: 0)
    monkeypatch.setattr(work_command.sandbox, "remove_leftover_containers", lambda: 0)

    assert cli.main(["work", "acme/widgets", "--yolo", *arguments]) == 0

    assert taken == [workers]


def test_work_goes_on_with_an_issue_whose_pull_request_is_open_at_the_limit(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli.main(["plan", ISSUE.url])
    publish_first(labelled, agent_runs)
    configure("max_open_pull_requests = 1\n")
    github.open_pull_requests = [
        PullRequest(7, PULL_REQUEST_URL, branch="wonka/42-add-a-feature")
    ]
    capsys.readouterr()

    assert cli.main(["work", "acme/widgets"]) == 0

    assert f"Nothing to do. Pull request: {PULL_REQUEST_URL}" in (
        capsys.readouterr().out
    )


def test_the_limit_counts_each_repositorys_own_pull_requests(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(
        '[github]\nrepositories = ["acme/widgets", "other/gadgets"]\n'
        "max_open_pull_requests = 1\n"
    )
    gadget = IssueReference("other", "gadgets", 9)
    github.issue_labels = {ISSUE.number: {"wonka"}, gadget.number: {"wonka"}}
    github.by_repository = {
        "acme/widgets": [LabelledIssue(ISSUE)],
        "other/gadgets": [LabelledIssue(gadget)],
    }
    github.pull_requests_by_repository = {
        "acme/widgets": [
            PullRequest(6, "https://github.com/acme/widgets/pull/6", branch="wonka/9-x")
        ],
        "other/gadgets": [],
    }
    worked: list[IssueReference] = []
    monkeypatch.setattr(
        work_command,
        "_work_on",
        lambda github, reference: worked.append(reference) or 0,
    )

    assert cli.main(["work"]) == 0

    assert worked == [gadget]
    assert printed(capsys.readouterr().out) == [
        f"Issue {ISSUE.url}",
        WAITING,
        f"Issue {gadget.url}",
    ]


def test_a_pull_request_opened_by_work_counts_toward_the_limit(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("max_open_pull_requests = 1\n")
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    github.issue_labels[43] = {"wonka"}
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert printed(capsys.readouterr().out) == [
        f"Issue {ISSUE.url}",
        PULL_REQUEST_URL,
        f"Issue {later.url}",
        WAITING,
    ]


def test_an_issue_without_the_label_holds_no_place_under_the_limit(
    labelled: StoredPlan, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    configure("max_open_pull_requests = 1\n")
    later = IssueReference("acme", "widgets", 43)
    github.issue_labels[43] = set()
    in_review = in_review_module.InReview(cast(GitHub, github), 1)
    held: list[int] = []

    def work_on(github: object, reference: object) -> int:
        held.append(in_review.reserved.get("acme/widgets", 0))
        return 0

    monkeypatch.setattr(work_command, "_work_on", work_on)

    assert not work_command._take(cast(GitHub, github), LabelledIssue(later), in_review)

    assert held == [0]


@pytest.mark.parametrize("first", [42, 43])
def test_work_reserves_the_pull_request_limit(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    first: int,
) -> None:
    configure("max_open_pull_requests = 1\n")
    later = IssueReference("acme", "widgets", 43)
    github.labelled = [LabelledIssue(ISSUE), LabelledIssue(later)]
    github.issue_labels[43] = {"wonka"}
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]
    reserved = threading.Event()
    refused = threading.Event()
    take_place = in_review_module.InReview.take_place
    work_on = work_command._work_on

    def in_order(
        in_review: in_review_module.InReview, reference: IssueReference
    ) -> object:
        """Let `first` reserve the place before the other issue asks for it."""
        if reference.number != first:
            assert reserved.wait(10)
        place = take_place(in_review, reference)
        (reserved if reference.number == first else refused).set()
        return place

    def after_the_refusal(github_: GitHub, reference: IssueReference) -> int:
        """Hold the place until the other issue has been told to wait."""
        assert refused.wait(10)
        return work_on(github_, reference)

    monkeypatch.setattr(in_review_module.InReview, "take_place", in_order)
    monkeypatch.setattr(work_command, "_work_on", after_the_refusal)

    assert cli.main(["work", "acme/widgets", "--workers", "2"]) == 0

    assert len(github.created) == 1
    plans = [labelled, StoredPlan(labelled.parent.parent / "43")]
    assert sum(plan.exists() for plan in plans) == 1
    assert any("Waiting:" in line for line in printed(capsys.readouterr().out))


def test_work_gives_back_a_reserved_place_when_no_pull_request_opens(
    github: FakeGitHub,
) -> None:
    later = IssueReference("acme", "widgets", 43)
    in_review = in_review_module.InReview(cast(GitHub, github), 1)

    place = in_review.take_place(ISSUE)
    assert place.outcome == "reserved"
    assert in_review.take_place(later).outcome == "wait"

    in_review.finish(place, has_open_pr=False)

    assert in_review.take_place(later).outcome == "reserved"

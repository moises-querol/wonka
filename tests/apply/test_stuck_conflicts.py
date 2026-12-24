"""Conflicts between work that stopped unfinished and its base branch."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub, notices
from helpers import (
    BRANCH,
    FakeAgentRuns,
    StoredPlan,
    configure,
    failed,
    git,
    read_log,
    spent,
    verdict,
    writes,
)

from wonka import cli
from wonka.git import Comment, GitError, IssueReference, LabelledIssue, Pusher

RESOLVED = "VALUE = 9\nOTHER = 1\n"
UNMET = verdict(False, "Docs are updated", "README has no section")
WORK = ["work", "acme/widgets"]


@pytest.fixture
def stuck(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
) -> StoredPlan:
    """Work with `wk-stuck`, whose branch now conflicts with main."""
    github.labelled = [LabelledIssue(IssueReference("acme", "widgets", 42))]
    github.issue_labels[42] = {"wonka"}
    agent_runs.script = [writes("feature.py"), UNMET, lambda tools: "Stuck.", UNMET]
    assert cli.main(WORK) == 1
    log = read_log(plan)
    assert log["runs"][-1]["outcome"] == "stalled"
    assert "wk-stuck" in log["status_labels"]
    configure("[apply]\nmax_rounds = 2\n")
    push_to_origin("feature.py", "VALUE = 9\n")
    agent_runs.forget()
    capsys.readouterr()
    return plan


def _comment(github: FakeGitHub) -> None:
    github.on_pull_request.append(
        Comment(202, "conversation", "maintainer", "OWNER", "Rename it.", "t")
    )


def _assert_still_stuck(issue: StoredPlan, before: dict[str, object]) -> None:
    log = read_log(issue)
    for key in ("status", "criteria", "draft_state", "pull_request", "status_labels"):
        assert log[key] == before[key]
    assert log["waiting"]["situation"] == "attention"


def test_a_conflict_on_a_stuck_draft_is_resolved_without_a_comment(
    stuck: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = read_log(stuck)
    asked = notices(github)
    agent_runs.script = [writes("feature.py", RESOLVED, "Kept both values.")]

    assert cli.main(WORK) == 0

    (request,) = agent_runs.requests
    assert request.startswith("Rebasing the branch onto main")
    assert git(origin, "show", f"{BRANCH}:feature.py") == RESOLVED.strip()
    git(origin, "merge-base", "--is-ancestor", "main", BRANCH)
    run = read_log(stuck)["runs"][-1]
    assert (run["trigger"], run["outcome"], run["rounds"]) == (
        "conflicts",
        "updated",
        [],
    )
    assert run["tests"]["exit_code"] == 0
    assert "its pull request stays a draft" in capsys.readouterr().out
    _assert_still_stuck(stuck, before)
    # The description still lists what is unmet, and nobody is asked again.
    assert 7 not in github.bodies
    assert notices(github) == asked

    agent_runs.forget()
    assert cli.main(WORK) == 0
    assert agent_runs.requests == []
    assert len(read_log(stuck)["runs"]) == 2


def test_failing_tests_leave_the_branch_and_wait_for_the_base_to_move(
    stuck: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = read_log(stuck)
    asked = notices(github)
    pushed = git(origin, "rev-parse", BRANCH)
    suite_results.append(failed("E   assert broken"))
    agent_runs.script = [writes("feature.py", RESOLVED)]

    assert cli.main(WORK) == 1

    assert "assert broken" in capsys.readouterr().err
    assert git(origin, "rev-parse", BRANCH) == pushed
    clone = stuck.parent / "repo"
    assert git(clone, "rev-parse", "HEAD") == pushed
    assert git(clone, "status", "--porcelain") == ""
    run = read_log(stuck)["runs"][-1]
    assert (run["outcome"], run["rounds"]) == ("not_updated", [])
    _assert_still_stuck(stuck, before)
    assert notices(github) == asked

    # The same two commits are not tried again.
    agent_runs.forget()
    assert cli.main(WORK) == 0
    assert agent_runs.requests == []
    assert "could not be resolved" in capsys.readouterr().out

    push_to_origin("feature.py", "VALUE = 10\n")
    agent_runs.script = [writes("feature.py", RESOLVED)]
    assert cli.main(WORK) == 0
    assert read_log(stuck)["runs"][-1]["outcome"] == "updated"


def test_conflicts_left_unresolved_leave_the_branch_and_the_issue_stuck(
    stuck: StoredPlan,
    agent_runs: FakeAgentRuns,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = read_log(stuck)
    pushed = git(origin, "rev-parse", BRANCH)
    agent_runs.script = [lambda tools: "Tried.", lambda tools: "Tried again."]

    assert cli.main(WORK) == 1

    assert "are still unresolved in: feature.py." in capsys.readouterr().err
    assert git(origin, "rev-parse", BRANCH) == pushed
    assert read_log(stuck)["runs"][-1]["outcome"] == "not_updated"
    _assert_still_stuck(stuck, before)


def test_a_comment_on_a_conflicting_stuck_draft_resolves_before_the_rounds(
    stuck: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    _comment(github)
    agent_runs.script = [
        writes("feature.py", RESOLVED),
        writes("feature.py", "RENAMED = 9\n"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(WORK) == 0

    rebase_request, round_request = agent_runs.requests[:2]
    assert rebase_request.startswith("Rebasing the branch onto main")
    assert "Rename it." in round_request
    git(origin, "merge-base", "--is-ancestor", "main", BRANCH)
    run = read_log(stuck)["runs"][-1]
    assert (run["trigger"], run["outcome"]) == ("pr_comments", "published")
    assert [step["resolved"] for step in run["rebase"]] == [True]


def test_a_comment_whose_conflicts_stay_runs_no_round_and_is_not_tried_for_ever(
    stuck: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    pushed = git(origin, "rev-parse", BRANCH)
    _comment(github)
    agent_runs.script = [lambda tools: "Tried.", lambda tools: "Tried again."]

    assert cli.main(WORK) == 1

    assert git(origin, "rev-parse", BRANCH) == pushed
    log = read_log(stuck)
    assert (log["runs"][-1]["outcome"], log["runs"][-1]["rounds"]) == ("stalled", [])
    assert "wk-stuck" in log["status_labels"]
    # The person who commented is told on the draft what stopped it.
    assert "are still unresolved in: feature.py." in notices(github)[-1]
    agent_runs.forget()

    assert cli.main(WORK) == 0
    assert agent_runs.requests == []


def test_an_update_the_provider_refused_is_tried_again_and_starts_no_round(
    stuck: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    before = read_log(stuck)
    agent_runs.script = [spent]
    with pytest.raises(SystemExit):
        cli.main(WORK)
    assert read_log(stuck)["runs"][-1]["outcome"] == "out_of_credit"
    agent_runs.model.probe_outcome = "tool_call"
    agent_runs.forget()
    agent_runs.script = [writes("feature.py", RESOLVED)]

    assert cli.main(WORK) == 0

    assert len(agent_runs.requests) == 1
    assert read_log(stuck)["runs"][-1]["outcome"] == "updated"
    _assert_still_stuck(stuck, before)


def test_outages_in_a_row_stop_the_updates(
    stuck: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    def outage(tools: object) -> str:
        raise GitError("gh failed: gh: Bad Gateway (HTTP 502)")

    agent_runs.script = [outage] * 7
    for _ in range(7):
        cli.main(WORK)

    outcomes = [run["outcome"] for run in read_log(stuck)["runs"]]
    assert outcomes == ["stalled", *["unavailable"] * 5]


def test_a_spent_daily_budget_starts_no_update(
    stuck: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = read_log(stuck)
    monkeypatch.setattr("wonka.apply.work.max_tokens_per_repository_per_day", lambda: 0)

    assert cli.main(["apply", str(stuck)]) == 0

    assert agent_runs.requests == []
    assert read_log(stuck)["runs"] == before["runs"]


def test_a_persons_push_that_conflicts_is_judged_before_the_update(
    stuck: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:

    push_to_origin("docs.md", "# Docs\n", BRANCH)
    head = git(origin, "rev-parse", BRANCH).strip()
    assert github.pull_request is not None
    github.pull_request = replace(github.pull_request, head_commit=head)
    github.pushers[head] = Pusher("maintainer", bot=False)
    github.associations = {"maintainer": "OWNER"}
    agent_runs.script = [UNMET]
    assert cli.main(WORK) == 1
    assert read_log(stuck)["runs"][-1]["trigger"] == "recheck"

    agent_runs.script = [writes("feature.py", RESOLVED)]
    assert cli.main(WORK) == 0
    assert read_log(stuck)["runs"][-1]["outcome"] == "updated"
    assert git(origin, "show", f"{BRANCH}:docs.md") == "# Docs"

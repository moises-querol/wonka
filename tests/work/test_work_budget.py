from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from fake_github import FakeGitHub
from helpers import (
    SPLIT_PLAN,
    FakeAgentRuns,
    StoredPlan,
    configure,
    printed,
    read_log,
    verdict,
    write_log,
    writes,
)
from langchain_core.tools import BaseTool

from wonka import cli
from wonka.apply import work as apply_work
from wonka.git import (
    GitHub,
    IssueReference,
    LabelledIssue,
)
from wonka.store import open_store
from wonka.work import command as work_command
from wonka.workspace import budget as budget_module
from wonka.workspace.budget import daily_reset, daily_tokens_spent

ISSUE = IssueReference("acme", "widgets", 42)


def test_a_repository_over_its_daily_budget_waits_until_the_next_day(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    today = datetime.now(UTC).date()
    open_store(tmp_path / "workspace").add_daily_tokens("acme/widgets", today, 100)

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    waiting = [
        line for line in printed(capsys.readouterr().out) if line.startswith("Waiting:")
    ]
    assert len(waiting) == 1
    assert "acme/widgets" in waiting[0]
    assert "max_tokens_per_repository_per_day" in waiting[0]
    assert f"They go on at {daily_reset()}" in waiting[0]

    monkeypatch.setattr(budget_module, "_today", lambda: today + timedelta(days=1))
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(agent_runs.requests) == 3
    assert len(github.created) == 1


def test_serve_steps_wait_for_the_daily_budget_too(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    today = datetime.now(UTC).date()
    open_store(tmp_path / "workspace").add_daily_tokens("acme/widgets", today, 100)

    assert work_command.step(cast(GitHub, github), ISSUE) is False

    assert agent_runs.requests == []
    assert "Waiting:" in capsys.readouterr().out


def test_a_plan_that_no_apply_follows_counts_toward_the_daily_budget(
    labelled: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 1000000\n")
    monkeypatch.setattr(apply_work, "spent_tokens", lambda log: 42)
    agent_runs.script = [lambda tools: SPLIT_PLAN]

    cli.main(["work", "acme/widgets"])

    store = open_store(tmp_path / "workspace")
    assert daily_tokens_spent(store, "acme/widgets") == 42


def test_a_run_that_crosses_the_daily_budget_stops_at_the_round_boundary(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    log = read_log(plan.parent)
    log["planning"][-1]["usage"] = {"input_tokens": 40, "output_tokens": 10}
    write_log(plan.parent, log)
    store = open_store(tmp_path / "workspace")

    def spends_the_day(tools: dict[str, BaseTool]) -> str:
        writes("feature.py")(tools)
        # Another serve worker spends the rest of the day's budget mid-round.
        spent = daily_tokens_spent(store, "acme/widgets")
        store.add_daily_tokens("acme/widgets", datetime.now(UTC).date(), 100 - spent)
        return "Changed files."

    agent_runs.script = [spends_the_day, verdict(met=False)]

    assert cli.main(["work", "acme/widgets"]) == 0

    # The first round finished; the check that precedes the second stopped it.
    assert len(agent_runs.requests) == 2
    assert read_log(plan)["runs"][-1]["outcome"] == "budget"
    output = printed(capsys.readouterr().out)
    assert any("daily token budget" in line for line in output)
    status = github.status()
    assert "### Wonka: Stopped: the repository reached its daily token budget" in status
    assert "**Tokens counted:** 50 for this issue" in status


def _stored_usage(plan: StoredPlan, counted: int | None) -> None:
    """Give the issue's log 50 tokens, `counted` of them already; None if never."""
    log = read_log(plan.parent)
    log["planning"][-1]["usage"] = {"input_tokens": 40, "output_tokens": 10}
    log.pop("budget_counted", None)
    if counted is not None:
        log["budget_counted"] = counted
    write_log(plan.parent, log)


def test_tokens_spent_before_counting_began_stay_out_of_todays_budget(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    _stored_usage(plan, counted=None)
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["work", "acme/widgets"]) == 0

    store = open_store(tmp_path / "workspace")
    assert daily_tokens_spent(store, "acme/widgets") == 0
    assert read_log(plan)["budget_counted"] == 50


def test_todays_tokens_are_counted_while_no_limit_is_set(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
) -> None:
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    _stored_usage(plan, counted=20)
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["work", "acme/widgets"]) == 0

    store = open_store(tmp_path / "workspace")
    assert daily_tokens_spent(store, "acme/widgets") == 30

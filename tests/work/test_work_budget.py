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
    messages,
    read_log,
    spend,
    verdict,
    write_log,
    writes,
)
from langchain_core.tools import BaseTool

from wonka import cli
from wonka.git import (
    GitHub,
    IssueReference,
    LabelledIssue,
)
from wonka.store import DATABASE, UsageRow, open_store
from wonka.work import command as work_command
from wonka.workspace import budget as budget_module
from wonka.workspace import usage as usage_module
from wonka.workspace.budget import daily_reset, daily_tokens_spent
from wonka.workspace.log import Planning

ISSUE = IssueReference("acme", "widgets", 42)


def _used(planning: Planning, started: datetime, tokens: int) -> Planning:
    """The planning as one that started then and used that many tokens."""
    usage: dict[str, object] = {"input_tokens": tokens, "output_tokens": 0}
    return {**planning, "started_at": started.isoformat(), "usage": usage}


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
    spend(
        open_store(tmp_path / "workspace", tmp_path / "workspace" / DATABASE),
        "acme/widgets",
        today,
        100,
    )

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    waiting = [line for line in messages(capsys.readouterr().out) if "Waiting:" in line]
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
    spend(
        open_store(tmp_path / "workspace", tmp_path / "workspace" / DATABASE),
        "acme/widgets",
        today,
        100,
    )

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
    hour = f"{datetime.now(UTC).date()}T12"
    row = UsageRow(hour, "plan", "m", "", input=42)
    monkeypatch.setattr(usage_module, "usage_rows", lambda log: [row])
    agent_runs.script = [lambda tools: SPLIT_PLAN]

    cli.main(["work", "acme/widgets"])

    store = open_store(tmp_path / "workspace", tmp_path / "workspace" / DATABASE)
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
    store = open_store(tmp_path / "workspace", tmp_path / "workspace" / DATABASE)

    def spends_the_day(tools: dict[str, BaseTool]) -> str:
        writes("feature.py")(tools)
        # Another serve worker spends the rest of the day's budget mid-round.
        spent = daily_tokens_spent(store, "acme/widgets")
        spend(store, "acme/widgets", datetime.now(UTC).date(), 100 - spent)
        return "Changed files."

    agent_runs.script = [spends_the_day, verdict(met=False)]

    assert cli.main(["work", "acme/widgets"]) == 0

    # The first round finished; the check that precedes the second stopped it.
    assert len(agent_runs.requests) == 2
    assert read_log(plan)["runs"][-1]["outcome"] == "budget"
    output = messages(capsys.readouterr().out)
    assert any("daily token budget" in line for line in output)
    status = github.status()
    assert "### Wonka: Stopped: the repository reached its daily token budget" in status
    assert "**Tokens counted:** 50 for this issue" in status


def test_only_todays_tokens_of_an_issue_count_toward_the_limit(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
) -> None:
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    today = datetime.now(UTC)
    earlier = today - timedelta(days=3)
    log = read_log(plan.parent)
    (planning,) = log["planning"]
    log["planning"] = [
        _used(planning, earlier, 50_000),
        _used(planning, today, 30),
    ]
    write_log(plan.parent, log)
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    # Counted with no limit set, so one set later in the day counts all of it.
    assert cli.main(["work", "acme/widgets"]) == 0

    store = open_store(tmp_path / "workspace", tmp_path / "workspace" / DATABASE)
    assert daily_tokens_spent(store, "acme/widgets") == 30
    assert store.daily_tokens("acme/widgets", earlier.date()) == 50_000

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from fake_github import FakeGitHub
from helpers import (
    SPLIT_PLAN,
    FakeAgentRuns,
    configure,
    printed,
    read_log,
    verdict,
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
from wonka.work import command as work_command
from wonka.workspace.budget import daily_tokens_spent
from wonka.workspace.issue import IssueWorkspace

ISSUE = IssueReference("acme", "widgets", 42)


def test_a_repository_over_its_daily_budget_waits_until_the_next_day(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    budget = IssueWorkspace.for_issue(tmp_path / "workspace", ISSUE).budget(
        "acme/widgets"
    )
    today = datetime.now(UTC).date().isoformat()
    budget.write_text(json.dumps({"day": today, "tokens": 100}), encoding="utf-8")

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    waiting = [
        line for line in printed(capsys.readouterr().out) if line.startswith("Waiting:")
    ]
    assert len(waiting) == 1
    assert "acme/widgets" in waiting[0]
    assert "max_tokens_per_repository_per_day" in waiting[0]

    budget.write_text(
        json.dumps({"day": "2000-01-01", "tokens": 100}), encoding="utf-8"
    )
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(agent_runs.requests) == 3
    assert len(github.created) == 1


def test_serve_steps_wait_for_the_daily_budget_too(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    budget = IssueWorkspace.for_issue(tmp_path / "workspace", ISSUE).budget(
        "acme/widgets"
    )
    budget.parent.mkdir(parents=True, exist_ok=True)
    today = datetime.now(UTC).date().isoformat()
    budget.write_text(json.dumps({"day": today, "tokens": 100}), encoding="utf-8")

    assert work_command.step(cast(GitHub, github), ISSUE) is False

    assert agent_runs.requests == []
    assert "Waiting:" in capsys.readouterr().out


def test_a_plan_that_no_apply_follows_counts_toward_the_daily_budget(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 1000000\n")
    monkeypatch.setattr(apply_work, "spent_tokens", lambda log: 42)
    agent_runs.script = [lambda tools: SPLIT_PLAN]

    cli.main(["work", "acme/widgets"])

    workspace = IssueWorkspace.for_issue(tmp_path / "workspace", ISSUE)
    assert daily_tokens_spent(workspace, "acme/widgets") == 42


def test_a_run_that_crosses_the_daily_budget_stops_at_the_round_boundary(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[budget]\nmax_tokens_per_repository_per_day = 100\n")
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[ISSUE.number] = {"wonka"}
    log_path = plan.parent / "log.json"
    log = json.loads(log_path.read_text(encoding="utf-8"))
    log["planning"][-1]["usage"] = {"input_tokens": 40, "output_tokens": 10}
    log_path.write_text(json.dumps(log), encoding="utf-8")
    budget = IssueWorkspace.for_issue(tmp_path / "workspace", ISSUE).budget(
        "acme/widgets"
    )
    today = datetime.now(UTC).date().isoformat()

    def spends_the_day(tools: dict[str, BaseTool]) -> str:
        writes("feature.py")(tools)
        # Another serve worker spends the rest of the day's budget mid-round.
        budget.write_text(json.dumps({"day": today, "tokens": 100}), encoding="utf-8")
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

from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import (
    FakeAgentRuns,
    FakeGitHub,
    failed,
    read_log,
    verdict,
    writes,
)

from wonka import cli
from wonka.agent import StepLimitError
from wonka.implement import command as implement_command
from wonka.workspace import audit_log


def test_failing_tests_start_another_round(
    plan: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
) -> None:
    suite_results.append(failed("E   assert broken"))
    agent_runs.script = [
        writes("feature.py", report="First attempt."),
        writes("feature.py", "VALUE = 2\n"),
        verdict(),
    ]

    assert cli.main(["implement", str(plan)]) == 0

    second = agent_runs.requests[1]
    assert second.startswith("The full test suite fails after the previous round.")
    assert "- feature.py" in second
    history = json.loads(second.split("Audit log of the work so far:\n")[1])
    assert history == {
        "rounds": [
            {
                "run": 1,
                "trigger": "plan",
                "round": 1,
                "input": "plan",
                "tool_calls": [],
                "report": "First attempt.",
                "tests": {"exit_code": 1, "output_tail": "E   assert broken"},
            }
        ]
    }
    first_round, second_round = read_log(plan)["runs"][0]["rounds"]
    assert first_round["tests"] == {"exit_code": 1, "output_tail": "E   assert broken"}
    assert first_round["review"] is None
    assert second_round["input"] == "test_failures"
    assert second_round["review"]["passed"] is True


def test_unmet_criteria_start_another_round(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [
        writes("feature.py"),
        verdict(False, "Docs are updated", "README has no section"),
        writes("README.md", "# Docs\n"),
        verdict(),
    ]

    assert cli.main(["implement", str(plan)]) == 0

    third = agent_runs.requests[2]
    assert third.startswith("The review of the previous round found acceptance")
    history = json.loads(third.split("Audit log of the work so far:\n")[1])
    assert history["rounds"][0]["review"] == {
        "tool_calls": [],
        "criteria": [
            {
                "criterion": "Docs are updated",
                "met": False,
                "evidence": "README has no section",
            }
        ],
        "passed": False,
    }
    second_review = agent_runs.requests[3]
    assert '"criterion": "Docs are updated"' in second_review
    first_round, second_round = read_log(plan)["runs"][0]["rounds"]
    assert first_round["review"]["passed"] is False
    assert second_round["input"] == "review_failures"


def test_a_review_without_verdicts_does_not_pass(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("WONKA_MAX_ROUNDS", "1")
    agent_runs.script = [writes("feature.py"), lambda tools: "Looks fine."]

    assert cli.main(["implement", str(plan)]) == 1

    assert "Every acceptance criterion has a verdict" in capsys.readouterr().err
    assert github.created == []


def test_a_review_cut_short_by_the_step_limit_fails_and_says_so_in_the_audit_log(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def records_one_then_runs_out(tools: dict[str, object]) -> str:
        verdict()(tools)
        raise StepLimitError("out of steps")

    monkeypatch.setenv("WONKA_MAX_ROUNDS", "1")
    agent_runs.script = [writes("feature.py"), records_one_then_runs_out]

    assert cli.main(["implement", str(plan)]) == 1

    assert github.created == []
    log = read_log(plan)
    review = log["runs"][0]["rounds"][0]["review"]
    assert review["passed"] is False
    assert [item["met"] for item in review["criteria"]] == [True, False]
    history = json.loads(audit_log(log))
    assert "step limit" in history["rounds"][0]["review"]["criteria"][1]["evidence"]


def test_a_round_that_hits_the_step_limit_still_gets_tested(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    def writes_then_runs_out(tools: dict[str, object]) -> str:
        writes("feature.py")(tools)
        raise StepLimitError("out of steps")

    agent_runs.script = [writes_then_runs_out, verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert "step limit" in (plan.parent / "report.md").read_text()
    assert read_log(plan)["status"] == "pr_open"


def test_the_review_agent_uses_its_own_model(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    review_model = object()
    monkeypatch.setattr(implement_command, "create_review_model", lambda: review_model)
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    implementer, reviewer, refactorer = agent_runs.created
    assert implementer["model"] is agent_runs.model
    assert reviewer["model"] is review_model
    assert refactorer["model"] is agent_runs.model
    assert [item.name for item in reviewer["tools"]] == [
        "list_files",
        "read_file",
        "search_files",
        "record_criterion",
    ]

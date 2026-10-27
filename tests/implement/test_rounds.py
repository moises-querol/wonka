from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import (
    FakeAgentRuns,
    FakeGitHub,
    assert_timed_in_order,
    configure,
    failed,
    fenced,
    read_log,
    verdict,
    writes,
)
from langchain_core.tools import BaseTool

from wonka import cli
from wonka.agent import StepLimitError
from wonka.implement import rounds
from wonka.implement.review import SECURITY_CRITERION, acceptance_criteria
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
    history = json.loads(fenced(second, "audit_log"))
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
    assert {key: first_round["tests"][key] for key in ("exit_code", "output_tail")} == {
        "exit_code": 1,
        "output_tail": "E   assert broken",
    }
    assert_timed_in_order(first_round, first_round["tests"], second_round)
    assert first_round["review"] is None
    assert second_round["input"] == "test_failures"
    assert second_round["review"]["passed"] is True


def test_the_review_runs_once_the_tests_pass(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []

    def run_pytest(repository: Path, timeout: int) -> CompletedProcess[str]:
        order.append("tests")
        return CompletedProcess([], 0, "", "")

    def review(tools: dict[str, BaseTool]) -> str | None:
        order.append("review")
        return verdict()(tools)

    monkeypatch.setattr(rounds, "run_pytest", run_pytest)
    agent_runs.script = [writes("feature.py"), review]

    assert cli.main(["implement", str(plan)]) == 0

    assert order[:2] == ["tests", "review"]


def test_a_failing_suite_gets_no_review(
    plan: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure("[implement]\nmax_rounds = 1\n")
    suite_results.append(failed("E   broken"))
    reviews: list[object] = []
    monkeypatch.setattr(rounds, "review", lambda **kwargs: reviews.append(kwargs))
    agent_runs.script = [writes("feature.py")]

    assert cli.main(["implement", str(plan)]) == 1

    assert reviews == []
    log = read_log(plan)
    run = log["runs"][0]
    assert run["rounds"][0]["review"] is None
    assert "criteria" not in log
    assert run["model_calls"] == []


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
    history = json.loads(fenced(third, "audit_log"))
    assert history["rounds"][0]["review"] == {
        "tool_calls": [],
        "criteria": [
            {
                "criterion": "Docs are updated",
                "met": False,
                "evidence": "README has no section",
            },
            {
                "criterion": SECURITY_CRITERION,
                "met": True,
                "evidence": "none is broken",
            },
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
    configure("[implement]\nmax_rounds = 1\n")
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
    def records_one_then_runs_out(tools: dict[str, BaseTool]) -> str:
        verdict()(tools)
        raise StepLimitError("out of steps")

    configure("[implement]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py"), records_one_then_runs_out]

    assert cli.main(["implement", str(plan)]) == 1

    assert github.created == []
    log = read_log(plan)
    review = log["runs"][0]["rounds"][0]["review"]
    assert review["passed"] is False
    assert [item["met"] for item in review["criteria"]] == [True, True, False]
    history = json.loads(audit_log(log))
    assert "step limit" in history["rounds"][0]["review"]["criteria"][-1]["evidence"]


def test_a_round_that_hits_the_step_limit_still_gets_tested(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    def writes_then_runs_out(tools: dict[str, BaseTool]) -> str:
        writes("feature.py")(tools)
        raise StepLimitError("out of steps")

    agent_runs.script = [writes_then_runs_out, verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert "step limit" in (plan.parent / "report.md").read_text()
    log = read_log(plan)
    assert log["status"] == "pr_open"
    (entry,) = log["runs"][0]["rounds"]
    assert_timed_in_order(entry, entry["tests"])


def test_review_agent_reads_only(plan: Path, agent_runs: FakeAgentRuns) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    _, reviewer, _ = agent_runs.created
    assert [item.name for item in reviewer["tools"]] == [
        "list_files",
        "read_file",
        "search_files",
        "record_criterion",
    ]


PLAN_WITH_CRITERIA = """\
## Summary
Add a feature.

## Acceptance criteria
- [ ] The feature works
- [x] `wonka --help` lists the
  new command
1. **Docs** are updated.

## Documentation
- README.md
"""


def test_acceptance_criteria_are_read_from_their_section_only() -> None:
    assert acceptance_criteria(PLAN_WITH_CRITERIA) == [
        "The feature works",
        "`wonka --help` lists the new command",
        "**Docs** are updated.",
    ]
    assert acceptance_criteria("# Generated plan\n") == []


def test_a_review_that_skips_a_required_criterion_does_not_pass(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    def judges_one_criterion(tools: dict[str, BaseTool]) -> str:
        tools["record_criterion"].invoke(
            {"criterion": "The feature works", "met": True, "evidence": "tested"}
        )
        return "Reviewed."

    plan.write_text(PLAN_WITH_CRITERIA)
    configure("[implement]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py"), judges_one_criterion]

    assert cli.main(["implement", str(plan)]) == 1

    no_verdict = "The review recorded no verdict on this criterion."
    assert read_log(plan)["criteria"] == [
        {"criterion": "The feature works", "met": True, "evidence": "tested"},
        {
            "criterion": "`wonka --help` lists the new command",
            "met": False,
            "evidence": no_verdict,
        },
        {"criterion": "**Docs** are updated.", "met": False, "evidence": no_verdict},
        {"criterion": SECURITY_CRITERION, "met": False, "evidence": no_verdict},
    ]
    assert github.created == []


def test_a_verdict_on_a_criterion_counts_however_it_is_formatted(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    def judges_every_criterion(tools: dict[str, BaseTool]) -> str:
        for criterion in [
            "the feature works",
            "wonka --help lists the new command",
            "Docs are updated",
            f"`{SECURITY_CRITERION.lower()}`.",
        ]:
            tools["record_criterion"].invoke(
                {"criterion": criterion, "met": True, "evidence": "tested"}
            )
        return "Reviewed."

    plan.write_text(PLAN_WITH_CRITERIA)
    agent_runs.script = [writes("feature.py"), judges_every_criterion]

    assert cli.main(["implement", str(plan)]) == 0

    assert [item["met"] for item in read_log(plan)["criteria"]] == [True] * 4
    assert len(github.created) == 1


def test_a_round_that_changes_nothing_stops_the_work_as_a_draft(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\ndraft = "never"\n')
    unmet = verdict(False, "Docs are updated", "README has no section")
    agent_runs.script = [
        writes("feature.py"),
        unmet,
        lambda tools: "The docs cannot be written.",
        unmet,
    ]

    assert cli.main(["implement", str(plan)]) == 1

    # Two rounds of an agent and a review; no third round and no refactor.
    assert len(agent_runs.requests) == 4
    created = github.created[0]
    assert created["draft"] is True
    assert "**Unfinished.**" in created["body"]
    assert (
        "Acceptance criteria are still unmet:\n- Docs are updated" in (created["body"])
    )
    log = read_log(plan)
    assert log["runs"][0]["outcome"] == "stalled"
    assert log["status"] == "pr_open"
    assert log["draft_state"] == "draft"
    assert "pull request stays a draft" in capsys.readouterr().err


def test_work_that_stalls_before_changing_anything_opens_no_pull_request(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [
        lambda tools: "Nothing can be done.",
        verdict(False, "Docs are updated", "README has no section"),
    ]

    assert cli.main(["implement", str(plan)]) == 1

    assert len(agent_runs.requests) == 2
    assert github.created == []
    log = read_log(plan)
    assert log["runs"][0]["outcome"] == "failed"
    assert log["status"] == "failed"


def _strip_step_times(value: object) -> None:
    """Remove the step times a log written before they existed would lack."""
    if isinstance(value, list):
        for item in value:
            _strip_step_times(item)
    elif isinstance(value, dict):
        if "run" not in value:
            value.pop("started_at", None)
            value.pop("finished_at", None)
        for item in value.values():
            _strip_step_times(item)


def test_a_log_without_step_times_is_resumed_shown_and_cleaned_as_before(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[implement]\nmax_rounds = 1\n")
    suite_results.append(failed("first failure"))
    agent_runs.script = [writes("feature.py")]
    assert cli.main(["implement", str(plan)]) == 1
    path = plan.parent / "log.json"
    log = json.loads(path.read_text(encoding="utf-8"))
    _strip_step_times(log)
    path.write_text(json.dumps(log), encoding="utf-8")
    assert "started_at" not in json.dumps(log["runs"][0]["rounds"])

    agent_runs.forget()
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]
    assert cli.main(["implement", str(plan)]) == 0
    capsys.readouterr()

    history = json.loads(fenced(agent_runs.requests[0], "audit_log"))
    assert [(item["run"], item["input"]) for item in history["rounds"]] == [(1, "plan")]
    assert read_log(plan)["status"] == "pr_open"
    assert cli.main(["status"]) == 0
    assert capsys.readouterr().out.split()[:2] == ["acme/widgets#42", "pr_open"]
    github.pull_request_states[7] = "merged"
    assert cli.main(["clean"]) == 0
    assert read_log(plan)["status"] == "merged"

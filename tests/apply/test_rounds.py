from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any
from unittest.mock import ANY

import pytest
from helpers import (
    FakeAgentRuns,
    FakeGitHub,
    Step,
    assert_timed_in_order,
    configure,
    failed,
    fenced,
    read_log,
    verdict,
    writes,
)
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.errors import GraphRecursionError

from wonka import cli, prompts
from wonka.agent import AgentProgress, StepLimitError
from wonka.apply import review as review_module
from wonka.apply import rounds
from wonka.apply import work as apply_work
from wonka.apply.review import SECURITY_CRITERION
from wonka.toolchain import Toolchain
from wonka.workspace.audit import audit_log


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

    assert cli.main(["apply", str(plan)]) == 0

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

    def run_pytest(
        repository: Path, toolchain: object, test: str, timeout: int
    ) -> CompletedProcess[str]:
        order.append("tests")
        return CompletedProcess([], 0, "", "")

    def review(tools: dict[str, BaseTool]) -> str | AIMessage | None:
        order.append("review")
        return verdict()(tools)

    monkeypatch.setattr(rounds, "run_test_suite", run_pytest)
    agent_runs.script = [writes("feature.py"), review]

    assert cli.main(["apply", str(plan)]) == 0

    assert order[:2] == ["tests", "review"]


def test_a_failing_suite_gets_no_review(
    plan: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure("[apply]\nmax_rounds = 1\n")
    suite_results.append(failed("E   broken"))
    reviews: list[object] = []
    monkeypatch.setattr(rounds, "review", lambda **kwargs: reviews.append(kwargs))
    agent_runs.script = [writes("feature.py")]

    assert cli.main(["apply", str(plan)]) == 1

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
        verdict(False, "The feature works", "README has no section"),
        writes("README.md", "# Docs\n"),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    third = agent_runs.requests[2]
    assert third.startswith("The review of the previous round found acceptance")
    history = json.loads(fenced(third, "audit_log"))
    assert history["rounds"][0]["review"] == {
        "tool_calls": [],
        "criteria": [
            {
                "criterion": "The feature works",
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
    assert '"criterion": "The feature works"' in second_review
    first_round, second_round = read_log(plan)["runs"][0]["rounds"]
    assert first_round["review"]["passed"] is False
    assert second_round["input"] == "review_failures"


def test_a_review_without_verdicts_does_not_pass(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py"), lambda tools: "Looks fine."]

    assert cli.main(["apply", str(plan)]) == 1

    assert "Every acceptance criterion has a verdict" in capsys.readouterr().err
    assert github.created == []


class ReviewRuns:
    """Stand-in for the review's agent: each run records verdicts, then may stop.

    A run is `(verdicts, finishes)`: the criteria it records as met, and
    whether it ends within its steps. Each reports one tool call and usage,
    and a run cut short holds a conversation that reads one file.
    """

    def __init__(self, *runs: tuple[list[str], bool]) -> None:
        self.runs = list(runs)
        self.requests: list[str] = []

    def __call__(
        self,
        *,
        tools: list[BaseTool],
        request: str,
        on_progress: Any,
        **kwargs: object,
    ) -> str:
        self.requests.append(request)
        criteria, finishes = self.runs.pop(0)
        record = next(item for item in tools if item.name == "record_criterion")
        for criterion in criteria:
            record.invoke({"criterion": criterion, "met": True, "evidence": "seen"})
        number = len(self.requests)
        usage = {"input_tokens": number, "output_tokens": 1, "total_tokens": number + 1}
        on_progress(
            AgentProgress(
                [{"tool": "read_file", "path": f"{number}.py"}],
                {"m": usage},
                requests=[{"input": number, "seconds": 1.0}],
                retries=number,
            )
        )
        if not finishes:
            raise StepLimitError(
                "out of steps",
                [
                    HumanMessage(request),
                    AIMessage(
                        "Checking the feature.",
                        tool_calls=[
                            {
                                "name": "read_file",
                                "args": {"path": f"{number}.py"},
                                "id": f"call-{number}",
                            }
                        ],
                    ),
                    ToolMessage(
                        f"contents of {number}.py", tool_call_id=f"call-{number}"
                    ),
                ],
            )
        return "Reviewed."


def test_a_review_at_the_step_limit_is_finished_by_a_second_review(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = ["`wonka --help` lists the new command", "**Docs** are updated."]
    reviews = ReviewRuns(
        (["The feature works"], False), ([*others, SECURITY_CRITERION], True)
    )
    monkeypatch.setattr(review_module, "run_agent", reviews)
    plan.write_text(PLAN_WITH_CRITERIA)
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py")]

    assert cli.main(["apply", str(plan)]) == 0

    first, second = reviews.requests
    assert "step limit" not in first
    asked = second.split("\n\n", 1)[0]
    assert "reached its step or time limit" in asked
    assert asked.splitlines()[1:] == [
        f"- {criterion}" for criterion in [*others, SECURITY_CRITERION]
    ]
    review = read_log(plan)["runs"][0]["rounds"][0]["review"]
    assert review["passed"] is True
    assert len(review["criteria"]) == 4
    assert review["tool_calls"] == [
        {"tool": "read_file", "path": "1.py"},
        {"tool": "read_file", "path": "2.py"},
    ]
    assert review["usage"] == {
        "m": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
    }
    assert review["requests"] == [
        {"input": 1, "seconds": 1.0},
        {"input": 2, "seconds": 1.0},
    ]
    assert review["retries"] == 3


def test_a_second_review_gets_the_first_ones_transcript_instead_of_the_audit_log(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = ["`wonka --help` lists the new command", "**Docs** are updated."]
    reviews = ReviewRuns(
        (["The feature works"], False), ([*others, SECURITY_CRITERION], True)
    )
    monkeypatch.setattr(review_module, "run_agent", reviews)
    plan.write_text(PLAN_WITH_CRITERIA)
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py")]

    assert cli.main(["apply", str(plan)]) == 0

    first, second = reviews.requests
    assert "<audit_log>" in first
    assert "<transcript>" not in first
    assert "<audit_log>" not in second
    read = fenced(second, "transcript")
    assert "Agent: Checking the feature." in read
    assert "Tool call: read_file(path='1.py')" in read
    assert "Tool result: contents of 1.py" in read
    assert fenced(second, "plan") == fenced(first, "plan")
    assert fenced(second, "diff") == fenced(first, "diff")


@pytest.mark.parametrize("second_finishes", [False, True])
def test_a_review_still_unfinished_after_the_second_one_fails_the_round(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    second_finishes: bool,
) -> None:
    reviews = ReviewRuns((["The feature works"], False), ([], second_finishes))
    monkeypatch.setattr(review_module, "run_agent", reviews)
    plan.write_text(PLAN_WITH_CRITERIA)
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py")]

    assert cli.main(["apply", str(plan)]) == 1

    assert github.created == []
    assert len(reviews.requests) == 2
    log = read_log(plan)
    review = log["runs"][0]["rounds"][0]["review"]
    assert review["passed"] is False
    assert len(review["tool_calls"]) == 2
    evidence = [item["evidence"] for item in review["criteria"] if not item["met"]]
    history = json.loads(audit_log(log))
    unmet = history["rounds"][0]["review"]["criteria"]
    if second_finishes:
        assert evidence == ["The review recorded no verdict on this criterion."] * 3
    else:
        assert evidence == [
            "The review reached its step or time limit twice before recording "
            "all of its verdicts."
        ]
        assert "step or time limit" in unmet[-1]["evidence"]


def test_a_round_that_hits_the_step_limit_still_gets_tested(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    def writes_then_runs_out(tools: dict[str, BaseTool]) -> str:
        writes("feature.py")(tools)
        raise StepLimitError("out of steps")

    agent_runs.script = [writes_then_runs_out, verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert "step or time limit" in (plan.parent / "report.md").read_text()
    log = read_log(plan)
    assert log["status"] == "pr_open"
    (entry,) = log["runs"][0]["rounds"]
    assert_timed_in_order(entry, entry["tests"])


def _writes_then_runs_out(tools: dict[str, BaseTool]) -> str:
    writes("feature.py")(tools)
    raise StepLimitError(
        "out of steps",
        [
            HumanMessage("Implement the plan."),
            AIMessage(
                "Adding the feature.",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"path": "feature.py", "content": "VALUE = 1\n"},
                        "id": "1",
                    }
                ],
            ),
            ToolMessage("Wrote feature.py.", tool_call_id="1"),
        ],
    )


def test_a_round_at_the_step_limit_is_reported_by_its_model_without_tools(
    plan: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []

    def complete(
        *, model: object, system_prompt: str, request: str
    ) -> tuple[str, dict[str, object]]:
        calls.append((system_prompt, request))
        usage = {"input_tokens": 50, "output_tokens": 7, "total_tokens": 57}
        return "Wrote feature.py; its tests remain.\n", {"fake": usage}

    monkeypatch.setattr(rounds, "complete", complete)
    suite_results.append(failed("E   assert broken"))
    agent_runs.script = [_writes_then_runs_out, writes("feature.py", "V = 2\n")]
    agent_runs.script.append(verdict())

    assert cli.main(["apply", str(plan)]) == 0

    ((system, request),) = calls
    assert system == prompts.load("step_report.md")
    assert "Tool call: write_file(path='feature.py')" in fenced(request, "transcript")
    assert "Tool result: Wrote feature.py." in request
    assert "VALUE = 1" not in request
    assert fenced(request, "plan").strip() == plan.read_text().strip()
    report = (
        "The round ended at its step or time limit.\n\n"
        "Wrote feature.py; its tests remain."
    )
    first, _ = read_log(plan)["runs"][0]["rounds"]
    assert first["report"] == report
    assert first["usage"] == {
        "fake": {"input_tokens": 50, "output_tokens": 7, "total_tokens": 57}
    }
    history = json.loads(fenced(agent_runs.requests[1], "audit_log"))
    assert history["rounds"][0]["report"] == report


@pytest.mark.parametrize("failure", [None, RuntimeError("the model is down")])
def test_without_a_report_at_the_step_limit_the_round_says_so_and_goes_on(
    plan: Path,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception | None,
) -> None:
    if failure:

        def complete(**kwargs: object) -> tuple[str, dict[str, object]]:
            raise failure

        monkeypatch.setattr(rounds, "complete", complete)
    agent_runs.script = [_writes_then_runs_out, verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    (entry,) = read_log(plan)["runs"][0]["rounds"]
    assert entry["report"] == (
        "The round ended at its step or time limit before the agent wrote its report."
    )
    assert entry["usage"] == {}
    assert read_log(plan)["status"] == "pr_open"


def test_review_agent_reads_only(plan: Path, agent_runs: FakeAgentRuns) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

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


def test_a_review_that_skips_a_required_criterion_does_not_pass(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    def judges_one_criterion(tools: dict[str, BaseTool]) -> str:
        tools["record_criterion"].invoke(
            {"criterion": "The feature works", "met": True, "evidence": "tested"}
        )
        return "Reviewed."

    plan.write_text(PLAN_WITH_CRITERIA)
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py"), judges_one_criterion]

    assert cli.main(["apply", str(plan)]) == 1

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

    assert cli.main(["apply", str(plan)]) == 0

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
        lambda tools: "The docs still cannot be written.",
        unmet,
    ]

    assert cli.main(["apply", str(plan)]) == 1

    # Three rounds of an agent and a review; no fourth round and no refactor.
    assert len(agent_runs.requests) == 6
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
    unmet = verdict(False, "Docs are updated", "README has no section")
    agent_runs.script = [
        lambda tools: "Nothing can be done.",
        unmet,
        lambda tools: "Nothing can be done.",
        unmet,
    ]

    assert cli.main(["apply", str(plan)]) == 1

    assert len(agent_runs.requests) == 4
    assert github.created == []
    log = read_log(plan)
    assert log["runs"][0]["outcome"] == "failed"
    assert log["status"] == "failed"


def test_a_round_that_answers_without_changing_a_file_is_told_so(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [
        lambda tools: "## Summary\n\nThe plan, repeated instead of carried out.",
        verdict(False),
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["apply", str(plan)]) == 0

    log = read_log(plan)
    first, second = log["runs"][0]["rounds"]
    assert first["input"] == "plan"
    assert second["input"] == "no_change"
    assert "The previous round changed no file." in agent_runs.requests[2]
    assert log["runs"][0]["outcome"] == "published"
    assert len(github.created) == 1


def _reads_until_the_step_limit(tools: dict[str, BaseTool]) -> str:
    tools["read_file"].invoke({"path": "app.py", "start_line": 1})
    raise StepLimitError("out of steps")


def test_a_round_cut_short_while_reading_gets_one_more_round(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    agent_runs.script = [
        _reads_until_the_step_limit,
        verdict(False),
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["apply", str(plan)]) == 0

    log = read_log(plan)
    first, second = log["runs"][0]["rounds"]
    assert first["report"].startswith("The round ended at its step or time limit")
    assert second["input"] == "review_failures"
    assert log["runs"][0]["outcome"] == "published"
    assert len(github.created) == 1


def test_a_second_round_cut_short_without_a_change_stops_the_work(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure("[apply]\nmax_rounds = 5\n")
    agent_runs.script = [
        _reads_until_the_step_limit,
        verdict(False),
        _reads_until_the_step_limit,
        verdict(False),
    ]

    assert cli.main(["apply", str(plan)]) == 1

    log = read_log(plan)
    assert len(log["runs"][0]["rounds"]) == 2
    assert log["runs"][0]["outcome"] == "failed"
    assert github.created == []


def test_each_step_logs_the_settings_it_ran_with(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [writes("feature.py", "VALUE = 1\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    log = read_log(plan)
    implementation = log["runs"][0]["rounds"][0]
    review = implementation["review"]
    settings = {"profile": ANY, "effort": ANY}
    assert implementation["settings"] == review["settings"] == settings
    assert implementation["max_steps"] > 0
    assert review["max_steps"] > 0
    assert "limit" not in implementation
    assert log["planning"][0]["settings"] == settings
    assert log["runs"][0]["model_calls"][0]["settings"] == settings
    assert "settings" not in audit_log(log)


def test_a_round_stopped_by_a_limit_logs_which_one(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    def write_then_stop(tools: dict[str, BaseTool]) -> str:
        writes("feature.py", "VALUE = 1\n")(tools)
        raise GraphRecursionError("out of steps")

    agent_runs.script = [write_then_stop, verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["runs"][0]["rounds"][0]["limit"] == "steps"


def _changing(value: int) -> Step:
    return writes("feature.py", f"VALUE = {value}\n")


def test_a_criterion_unmet_in_three_rounds_stops_the_work_as_a_draft(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure("[apply]\nmax_rounds = 6\n")
    agent_runs.script = [
        _changing(1),
        verdict(False, "Docs are updated"),
        _changing(2),
        verdict(False, "**Docs are updated.**"),
        _changing(3),
        verdict(False, "Docs are updated"),
    ]

    assert cli.main(["apply", str(plan)]) == 1

    run = read_log(plan)["runs"][0]
    assert (run["outcome"], len(run["rounds"])) == ("stalled", 3)
    assert github.created[0]["draft"] is True


def test_different_criteria_unmet_do_not_stop_the_rounds(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    configure("[apply]\nmax_rounds = 6\n")
    agent_runs.script = [
        _changing(1),
        verdict(False, "First"),
        _changing(2),
        verdict(False, "Second"),
        _changing(3),
        verdict(False, "First"),
        _changing(4),
        verdict(False, "Second"),
        _changing(5),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert len(read_log(plan)["runs"][0]["rounds"]) == 5


def test_reviews_without_a_verdict_do_not_stop_the_rounds(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    configure("[apply]\nmax_rounds = 6\n")
    agent_runs.script = [
        _changing(1),
        lambda tools: "No verdict.",
        _changing(2),
        lambda tools: "No verdict.",
        _changing(3),
        lambda tools: "No verdict.",
        _changing(4),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert len(read_log(plan)["runs"][0]["rounds"]) == 4


def test_a_second_refused_workflow_edit_in_a_failed_round_stops_the_work(
    plan: Path, agent_runs: FakeAgentRuns
) -> None:
    configure("[apply]\nmax_rounds = 6\n")

    def refused(value: int) -> Callable[[dict[str, BaseTool]], AIMessage]:
        def step(tools: dict[str, BaseTool]) -> AIMessage:
            _changing(value)(tools)
            return AIMessage(
                "Tried the workflow.",
                tool_calls=[
                    {
                        "name": "edit_file",
                        "args": {"path": ".github/workflows/ci.yml"},
                        "id": str(value),
                    }
                ],
            )

        return step

    agent_runs.script = [
        refused(1),
        verdict(False, "CI builds the image"),
        refused(2),
        verdict(False, "Another criterion"),
    ]

    assert cli.main(["apply", str(plan)]) == 1

    run = read_log(plan)["runs"][0]
    assert (run["outcome"], len(run["rounds"])) == ("stalled", 2)


def adds_a_web_app(test_script: str = "vitest run") -> Callable[..., str]:
    """Return a round that adds a Node app in `web/`, with its lock file."""
    files = {
        ".gitignore": "node_modules/\n",
        "web/package.json": json.dumps({"scripts": {"test": test_script}}),
        "web/package-lock.json": "{}",
    }

    def step(tools: dict[str, BaseTool]) -> str:
        for path, content in files.items():
            tools["write_file"].invoke({"path": path, "content": content})
        return "Added the web app."

    return step


def test_a_folder_a_round_adds_is_installed_and_tested_with_the_others(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    monkeypatch.setattr(
        apply_work,
        "install_dependencies",
        lambda repository, toolchains, timeout: events.extend(
            f"install {toolchain.folder}" for toolchain in toolchains
        ),
    )

    def run_tests(
        repository: Path, toolchain: Toolchain, test: str, timeout: int
    ) -> CompletedProcess[str]:
        events.append(f"test {toolchain.folder}")
        return CompletedProcess([], 0, "", "")

    monkeypatch.setattr(rounds, "run_test_suite", run_tests)
    agent_runs.script = [adds_a_web_app(), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert events == ["install web", "test .", "test web"]


def test_a_failing_folder_names_its_command_in_the_tests_output(
    plan: Path, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    failures = ["web"]

    def run_tests(
        repository: Path, toolchain: Toolchain, test: str, timeout: int
    ) -> CompletedProcess[str]:
        if toolchain.folder in failures:
            failures.remove(toolchain.folder)
            return CompletedProcess([], 1, "1 test failed\n", "")
        return CompletedProcess([], 0, "", "")

    monkeypatch.setattr(rounds, "run_test_suite", run_tests)
    agent_runs.script = [adds_a_web_app(), writes("feature.py"), verdict()]

    cli.main(["apply", str(plan)])

    first = read_log(plan)["runs"][0]["rounds"][0]
    assert first["tests"]["exit_code"] == 1
    assert first["tests"]["output_tail"] == "$ npm test in web/\n1 test failed\n"

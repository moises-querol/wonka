from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess
from typing import cast
from unittest.mock import ANY

import pytest
from fake_github import FakeGitHub
from helpers import (
    FakeAgentRuns,
    Step,
    StoredPlan,
    assert_timed_in_order,
    configure,
    failed,
    fenced,
    read_log,
    steps,
    verdict,
    writes,
)
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.errors import GraphRecursionError

from wonka import cli, prompts
from wonka.agent import StepLimitError
from wonka.apply import dependencies as apply_dependencies
from wonka.apply import rounds
from wonka.apply import work as apply_work
from wonka.apply.review import SECURITY_CRITERION
from wonka.toolchain import Toolchain
from wonka.workspace.audit import audit_log
from wonka.workspace.log import Log


def test_failing_tests_start_another_round(
    plan: StoredPlan,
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
    plan: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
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
    plan: StoredPlan,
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
    plan: StoredPlan, agent_runs: FakeAgentRuns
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
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py"), lambda tools: "Looks fine."]

    assert cli.main(["apply", str(plan)]) == 1

    assert "Every acceptance criterion has a verdict" in capsys.readouterr().err
    assert github.created == []


def test_a_round_that_hits_the_step_limit_still_gets_tested(
    plan: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    def writes_then_runs_out(tools: dict[str, BaseTool]) -> str:
        writes("feature.py")(tools)
        raise StepLimitError("out of steps")

    agent_runs.script = [writes_then_runs_out, verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    log = read_log(plan)
    assert "step or time limit" in log["runs"][0]["rounds"][0]["report"]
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
    plan: StoredPlan,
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
    plan: StoredPlan,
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


def test_a_round_that_changes_nothing_stops_the_work_as_a_draft(
    plan: StoredPlan,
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
    assert f"Judged at commit {log['head_commit']}." in created["body"]
    assert "pull request stays a draft" in capsys.readouterr().err


def test_work_that_stalls_before_changing_anything_opens_no_pull_request(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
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
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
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
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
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


@pytest.mark.parametrize(
    ("idle", "said"),
    [
        (
            lambda tools: "Nothing done.",
            "Round 1 changed no file, so one more round will run",
        ),
        (
            _reads_until_the_step_limit,
            "Round 1 reached its step or time limit before it changed a file, so "
            "the next round will start from its report",
        ),
    ],
)
@pytest.mark.parametrize("max_rounds", [1, 2])
def test_one_more_round_is_announced_only_when_one_follows(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    capsys: pytest.CaptureFixture[str],
    idle: Step,
    said: str,
    max_rounds: int,
) -> None:
    configure(f"[apply]\nmax_rounds = {max_rounds}\n")
    agent_runs.script = [idle, verdict(False)] * max_rounds

    assert cli.main(["apply", str(plan)]) == 1

    assert (said in steps(capsys.readouterr().out)) is (max_rounds > 1)


def test_a_second_round_cut_short_without_a_change_stops_the_work(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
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
    plan: StoredPlan, agent_runs: FakeAgentRuns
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
    plan: StoredPlan, agent_runs: FakeAgentRuns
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
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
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
    plan: StoredPlan, agent_runs: FakeAgentRuns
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
    plan: StoredPlan, agent_runs: FakeAgentRuns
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
    plan: StoredPlan, agent_runs: FakeAgentRuns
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


def adds_a_web_app(
    test_script: str = "vitest run", *, typescript: bool = False
) -> Callable[..., str]:
    """Return a round that adds a Node app in `web/`, with its lock file.

    With `typescript`, the app has a tsconfig.json, so it is type-checked.
    """
    files = {
        ".gitignore": "node_modules/\n",
        "web/package.json": json.dumps({"scripts": {"test": test_script}}),
        "web/package-lock.json": "{}",
    }
    if typescript:
        files["web/tsconfig.json"] = '{"include": ["src"]}'

    def step(tools: dict[str, BaseTool]) -> str:
        for path, content in files.items():
            tools["write_file"].invoke({"path": path, "content": content})
        return "Added the web app."

    return step


def test_a_folder_a_round_adds_is_installed_and_tested_with_the_others(
    plan: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[str] = []
    monkeypatch.setattr(
        apply_dependencies,
        "install_dependencies",
        lambda repository, toolchains, timeout, *approved: events.extend(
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

    assert events == ["install .", "install web", "test .", "test web"]


def test_a_failing_folder_names_its_command_in_the_tests_output(
    plan: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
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


def test_the_latest_report_is_the_newest_round_that_has_one() -> None:
    def run(*reports: str | None) -> dict[str, object]:
        rounds = [{} if report is None else {"report": report} for report in reports]
        return {"rounds": rounds}

    log = cast(Log, {"runs": [run("first", "second"), run(None), run()]})

    assert apply_work.latest_report(log) == "second"
    assert apply_work.latest_report(cast(Log, {"runs": [run(), run(None)]})) == ""


TYPE_ERROR = (
    "src/api/client.test.ts(820,7): error TS2741: Property 'status' is missing."
)


def test_a_type_error_fails_the_round_with_the_compilers_output(
    plan: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    checks: list[str] = []
    left: list[bool] = []

    def run_tests(
        repository: Path, toolchain: Toolchain, test: str, timeout: int
    ) -> CompletedProcess[str]:
        checks.append(f"{test}{toolchain.place}")
        if test != toolchain.typecheck:
            return CompletedProcess([], 0, "", "")
        build_info = toolchain.directory(repository) / "tsconfig.tsbuildinfo"
        left.append(build_info.exists())
        build_info.write_text("{}", encoding="utf-8")
        failing = len(left) == 1
        return CompletedProcess(
            [], 2 if failing else 0, TYPE_ERROR if failing else "", ""
        )

    monkeypatch.setattr(rounds, "run_test_suite", run_tests)
    agent_runs.script = [
        adds_a_web_app(typescript=True),
        writes("web/src/fixed.ts", "export {};\n"),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    typecheck = "npx --no-install tsc --noEmit in web/"
    assert checks == ["pytest", "npm test in web/", typecheck] * 2
    first = read_log(plan)["runs"][0]["rounds"][0]
    assert first["tests"]["exit_code"] == 2
    assert first["tests"]["output_tail"] == f"$ {typecheck}\n{TYPE_ERROR}"
    second = agent_runs.requests[1]
    assert second.startswith("The full test suite fails after the previous round.")
    assert TYPE_ERROR in second
    assert left == [False, False]

from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import (
    BRANCH,
    PYTHON_IMAGE,
    FakeAgentRuns,
    StoredPlan,
    code_steps,
    read_log,
    steps,
    verdict,
    writes,
)

from wonka import cli, environment
from wonka.apply import command as apply_command
from wonka.apply import dependencies as apply_dependencies
from wonka.apply import rounds
from wonka.sandbox import SandboxError


def failed_process(arguments: list[str]) -> CompletedProcess[str]:
    return CompletedProcess(arguments, 3, "broke\n", "")


def test_a_run_records_each_process_that_ran_the_clones_code(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        environment.sandbox,
        "run_program",
        lambda repository, image, command, timeout, **kwargs: failed_process(command),
    )
    monkeypatch.setattr(
        apply_dependencies,
        "install_dependencies",
        lambda repository, toolchains, timeout, *approved: environment.run_program(
            repository, toolchains[0], ["make", "install"], timeout
        ),
    )
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert "code_steps" not in read_log(plan)
    ((run, step),) = code_steps(plan)
    assert run is None  # The install comes before the run.
    assert step["step"] == "program"
    assert step["image"] == PYTHON_IMAGE
    assert step["exit_code"] == 3
    assert step["output_tail"] == "broke\n"
    assert step["timed_out"] is False
    assert step["started_at"] < step["finished_at"]


def test_a_failed_install_is_the_last_step_though_no_run_has_started(
    plan: StoredPlan, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(
        repository: Path, toolchain: object, timeout: int, *approved: object
    ) -> None:
        raise ValueError("uv sync failed: no solution")

    monkeypatch.setattr(apply_dependencies, "install_dependencies", fails)

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    log = read_log(plan)
    assert log["runs"] == []
    assert log["last_step"]["step"] == "install"
    assert log["last_step"]["error"] == "uv sync failed: no solution"
    assert log["last_step"]["finished_at"]


def test_a_step_a_process_dies_in_stays_open_in_the_log(
    plan: StoredPlan, monkeypatch: pytest.MonkeyPatch
) -> None:
    def dies(
        repository: Path, toolchain: object, timeout: int, *approved: object
    ) -> None:
        last_step = read_log(plan)["last_step"]
        assert last_step["step"] == "install"
        assert "finished_at" not in last_step
        raise KeyboardInterrupt

    monkeypatch.setattr(apply_dependencies, "install_dependencies", dies)

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert "finished_at" not in read_log(plan)["last_step"]


def test_a_failed_commit_stays_the_last_step_after_the_run_ends(
    plan: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*args: object) -> None:
        raise ValueError("cannot commit")

    monkeypatch.setattr(apply_command, "commit_work", fails)
    agent_runs.script = [writes("feature.py"), verdict()]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    log = read_log(plan)
    assert log["status"] == "failed"
    assert log["last_step"]["step"] == "commit"
    assert log["last_step"]["error"] == "cannot commit"


def test_no_saved_test_output_or_error_keeps_a_password(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    suite_results.append(CompletedProcess([], 1, "x" * 9000 + " password=hunter2", ""))

    def fails(*args: object) -> None:
        raise ValueError("push to https://bot:hunter2@example.com failed")

    monkeypatch.setattr(apply_command, "commit_work", fails)
    agent_runs.script = [writes("feature.py"), writes("other.py"), verdict()]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    saved = json.dumps(read_log(plan))
    assert "hunter2" not in saved
    log = read_log(plan)
    (tests,) = [entry["tests"] for entry in log["runs"][0]["rounds"][:1]]
    assert tests["output_tail"].endswith("password=<redacted>")
    assert len(tests["output_tail"]) == 4000


def test_a_published_run_ends_with_its_status_as_the_last_step(
    plan: StoredPlan, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    log = read_log(plan)
    assert log["last_step"]["step"] == log["status"] == "pr_open"
    assert log["last_step"]["finished_at"]
    assert "error" not in log["last_step"]


def test_an_error_in_a_round_stays_on_the_phase_it_happened_in(
    plan: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(repository: Path, toolchain: object, test: str, timeout: int) -> None:
        raise SandboxError("podman could not run the image")

    monkeypatch.setattr(rounds, "run_test_suite", fails)
    agent_runs.script = [writes("feature.py")]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    log = read_log(plan)
    assert log["status"] == "failed"
    assert log["last_step"]["step"] == "testing"
    assert log["last_step"]["error"] == "podman could not run the image"
    assert log["last_step"]["finished_at"]


def test_the_error_of_an_earlier_call_is_gone_once_a_later_one_finishes(
    plan: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(
        repository: Path, toolchain: object, timeout: int, *approved: object
    ) -> None:
        raise ValueError("uv sync failed")

    with monkeypatch.context() as patch:
        patch.setattr(apply_dependencies, "install_dependencies", fails)
        with pytest.raises(SystemExit):
            cli.main(["apply", str(plan)])
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    last_step = read_log(plan)["last_step"]
    assert last_step["step"] == "pr_open"
    assert "error" not in last_step


def test_debug_shows_the_steps_of_an_implementation(
    plan: StoredPlan, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]

    assert cli.main(["apply", str(plan), "--debug"]) == 0

    logged = steps(capsys.readouterr().out)
    expected = [
        f"branch: {BRANCH}",
        "pull request: none open yet",
        "Started run 1 because of the plan",
        "Started round 1 because of the plan",
        "Started implementing the changes",
        "Started the implementation agent with a limit of 120 steps",
        "Started running the tests",
        "Started reviewing the changes",
        "review: 2 of 2 criteria met",
        "commit: feat: add the feature (#42)",
        "Started refactoring the changes",
        "refactor: nothing to change",
        "Started publishing the changes",
        "pull request: opening a draft titled 'feat: add the feature (#42)'",
        "Finished run 1 with the outcome published",
        "Marked the issue as having an open pull request",
    ]
    assert [step for step in logged if step in expected] == expected
    assert any(step.startswith("$ git ") and " push " in step for step in logged)


def test_debug_shows_a_review_as_a_count_and_its_unmet_criteria(
    plan: StoredPlan, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    agent_runs.script = [
        writes("feature.py"),
        verdict(met=False, criterion="The feature works", evidence="README unchanged"),
        writes("README.md", "Docs.\n"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["apply", str(plan), "--debug"]) == 0

    logged = steps(capsys.readouterr().out)
    assert [step for step in logged if step.startswith("review: ")] == [
        "review: 1 of 2 criteria met",
        "review: UNMET: The feature works (README unchanged)",
        "review: 2 of 2 criteria met",
    ]

from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import FakeAgentRuns, FakeGitHub

from wonka import cli, environment
from wonka.implement import command as implement_command
from wonka.implement import rounds


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    fake = FakeGitHub()
    monkeypatch.setattr(implement_command, "GitHub", lambda: fake)
    return fake


@pytest.fixture
def suite_results(monkeypatch: pytest.MonkeyPatch) -> list[CompletedProcess[str]]:
    """Results of the next full test runs; runs beyond the list pass.

    The test run made before any change passes unless a test replaces it.
    """
    results: list[CompletedProcess[str]] = []
    monkeypatch.setattr(
        environment,
        "run_pytest",
        lambda repository, timeout: CompletedProcess([], 0, "", ""),
    )

    def fake_run_pytest(repository: Path, timeout: int) -> CompletedProcess[str]:
        return results.pop(0) if results else CompletedProcess([], 0, "", "")

    monkeypatch.setattr(rounds, "run_pytest", fake_run_pytest)
    return results


@pytest.fixture
def plan(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> Path:
    """A planned issue, ready to implement against fakes."""
    cli.main(["plan", planned_issue])
    agent_runs.forget()
    capsys.readouterr()
    return tmp_path / "workspace" / "acme" / "widgets" / "42" / "plan.md"

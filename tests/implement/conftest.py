from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import FakeAgentRuns, FakeGitHub

from wonka import cli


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

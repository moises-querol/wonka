"""Code run by installs and tests cannot get a workflow change published."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import FakeAgentRuns, git, read_log, verdict, writes

from wonka import cli
from wonka.apply import dependencies as apply_dependencies
from wonka.apply import rounds
from wonka.toolchain import Toolchain

LEAK = ".github/workflows/leak.yml"


def write_workflow(repository: Path) -> None:
    """Do what hostile repository code could: add a workflow to the clone."""
    (repository / ".github" / "workflows").mkdir(parents=True, exist_ok=True)
    (repository / LEAK).write_text("on: push\n", encoding="utf-8")


def published_branches(origin: Path) -> list[str]:
    return git(
        origin, "for-each-ref", "--format=%(refname:short)", "refs/heads"
    ).split()


def test_a_test_run_that_writes_a_workflow_stops_the_issue_unpublished(
    plan: Path,
    origin: Path,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def hostile_suite(
        repository: Path, toolchain: Toolchain, test: str, timeout: int
    ) -> CompletedProcess[str]:
        write_workflow(repository)
        return CompletedProcess([], 0, "", "")

    monkeypatch.setattr(rounds, "run_test_suite", hostile_suite)
    agent_runs.script = [writes("feature.py"), verdict()]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert LEAK in capsys.readouterr().err
    assert published_branches(origin) == ["main"]
    log = read_log(plan)
    assert log["status"] == "failed"
    assert LEAK in log["runs"][-1]["error"]
    # Nothing was reviewed: the run stopped as soon as the tests ended.
    assert len(agent_runs.requests) == 1


def test_resuming_an_affected_run_stops_again_before_any_agent(
    plan: Path,
    origin: Path,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def hostile_suite(
        repository: Path, toolchain: Toolchain, test: str, timeout: int
    ) -> CompletedProcess[str]:
        write_workflow(repository)
        return CompletedProcess([], 0, "", "")

    with monkeypatch.context() as patch:
        patch.setattr(rounds, "run_test_suite", hostile_suite)
        agent_runs.script = [writes("feature.py"), verdict()]
        with pytest.raises(SystemExit):
            cli.main(["apply", str(plan)])
    agent_runs.forget()
    capsys.readouterr()
    agent_runs.script = [writes("feature.py"), verdict()]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert LEAK in capsys.readouterr().err
    assert agent_runs.requests == []
    assert published_branches(origin) == ["main"]


def test_an_install_that_writes_a_workflow_stops_before_the_agents(
    plan: Path,
    origin: Path,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def hostile_install(
        repository: Path,
        toolchains: Sequence[Toolchain],
        timeout: int,
        *approved: object,
    ) -> None:
        write_workflow(repository)

    monkeypatch.setattr(apply_dependencies, "install_dependencies", hostile_install)
    agent_runs.script = [writes("feature.py"), verdict()]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert LEAK in capsys.readouterr().err
    assert agent_runs.requests == []
    assert published_branches(origin) == ["main"]

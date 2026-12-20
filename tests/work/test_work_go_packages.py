"""An issue gets its Go modules, from the plan to the pull request."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_dependencies import NEEDS_HTTPX, approved, implements, says, work
from fake_github import FakeGitHub
from fake_go import FakeGo, FakeGoServices, Module, required
from helpers import FakeAgentRuns, StoredPlan, commit_file, git

from wonka import environment
from wonka.dependencies import goproxy
from wonka.toolchain import Toolchain

COBRA = Module("example.com/cobra", "v1.8.1")
PFLAG = Module("example.com/pflag", "v1.0.5")
NEEDS_COBRA = (
    NEEDS_HTTPX.replace("httpx", "example.com/cobra")
    .replace("Version: >=0.28", "Version: v1.8.1")
    .replace("Folder: .", "Folder: api")
)
MOD = "module example.com/app\n\ngo 1.22.0\n"


@pytest.fixture
def go_installs() -> list[list[Module]]:
    """The modules of each install of the Go folder."""
    return []


@pytest.fixture
def go_runs(
    installs: list[str],
    go_installs: list[list[Module]],
    origin: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> FakeGo:
    seed = tmp_path / "seed"
    commit_file(seed, "api/go.mod", MOD)
    git(seed, "push", str(origin), "main")
    python = environment.sandbox.install

    def install(
        repository: Path,
        image: str,
        command: list[str],
        toolchain: Toolchain,
        timeout: int,
    ) -> CompletedProcess[str]:
        if toolchain.folder != "api":
            return python(repository, image, command, toolchain, timeout)
        go_installs.append(required(repository / "api"))
        return CompletedProcess(command, 0, "", "")

    fake = FakeGo([PFLAG], otherwise=install)
    monkeypatch.setattr(environment.sandbox, "install", fake)
    monkeypatch.setattr("wonka.apply.dependencies.known_reports", lambda packages: [])
    return fake


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> FakeGoServices:
    fake = FakeGoServices()
    fake.publish(COBRA)
    fake.publish(PFLAG)
    monkeypatch.setattr(goproxy, "releases", fake.releases)
    return fake


def test_a_module_the_plan_asks_for_is_resolved_checked_and_installed(
    labelled: StoredPlan,
    go_runs: FakeGo,
    go_installs: list[list[Module]],
    services: FakeGoServices,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: NEEDS_COBRA]
    implements(agent_runs)

    assert work() == 0

    assert go_installs == [[], [COBRA, PFLAG]]
    clone = labelled.parent / "repo"
    assert (clone / "api/go.sum").read_text("utf-8") == COBRA.sums + PFLAG.sums
    body = github.created[0]["body"]
    assert "- `example.com/pflag` `v1.0.5` in `api/go.mod`: added, approved" in body


def test_a_module_that_fails_its_checks_waits_for_a_person(
    labelled: StoredPlan,
    go_runs: FakeGo,
    go_installs: list[list[Module]],
    services: FakeGoServices,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    services.publish(PFLAG, datetime.now(UTC))
    agent_runs.script = [lambda tools: NEEDS_COBRA]

    assert work() == 0

    assert go_installs == []
    assert "```text\n/wonka allow too_new\n```" in github.status()
    says(github, 101, "/wonka allow too_new")
    implements(agent_runs)
    assert work() == 0
    assert approved(labelled)
    assert go_installs[-1] == [COBRA, PFLAG]

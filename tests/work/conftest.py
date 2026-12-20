"""Fixtures shared by the work tests."""

from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_dependencies import (
    NEEDS_HTTPX,
    FakeRegistry,
    dependency_settings,
    register,
)
from fake_github import FakeGitHub
from helpers import FakeAgentRuns, StoredPlan, configure

from wonka import environment
from wonka.apply import dependencies as apply_dependencies
from wonka.git import (
    IssueReference,
    LabelledIssue,
)
from wonka.toolchain import Toolchain

ISSUE = IssueReference("acme", "widgets", 42)


@pytest.fixture(autouse=True)
def fake_github(github: FakeGitHub) -> FakeGitHub:
    """Keep every work CLI test independent of the developer's GitHub login."""
    return github


@pytest.fixture
def labelled(
    planned_issue: str,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    tmp_path: Path,
) -> StoredPlan:
    """Issue 42 carries the label; return where its plan goes.

    `work` implements a plan right away, as it did before plan approval. The
    config file ends in `[github]`, so a test adds its settings without the
    header.
    """
    configure("[github]\n")
    # The issues Wonka files carry no label.
    github.filed_issues_listed = False
    github.labelled = [LabelledIssue(ISSUE)]
    github.issue_labels[42] = {"wonka"}
    return StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> FakeRegistry:
    fake = FakeRegistry()
    register(fake, monkeypatch)
    return fake


@pytest.fixture
def installs(origin: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The lock files installed, by the real steps in a fake sandbox."""
    installed: list[str] = []

    def install(
        repository: Path,
        image: str,
        command: list[str],
        toolchain: Toolchain,
        timeout: int,
    ) -> CompletedProcess[str]:
        lock = toolchain.directory(repository) / "uv.lock"
        installed.append(lock.read_text(encoding="utf-8"))
        return CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(environment.sandbox, "install", install)
    monkeypatch.setattr(
        apply_dependencies, "install_dependencies", environment.install_dependencies
    )
    return installed


@pytest.fixture
def asking(
    labelled: StoredPlan,
    registry: FakeRegistry,
    installs: list[str],
    agent_runs: FakeAgentRuns,
) -> StoredPlan:
    """An issue whose plan needs httpx; nothing has run yet."""
    agent_runs.script = [lambda tools: NEEDS_HTTPX]
    return labelled


@pytest.fixture
def waiting(asking: StoredPlan) -> StoredPlan:
    """The same, for an operator who has a person approve every list."""
    dependency_settings('new_packages = "ask"')
    return asking

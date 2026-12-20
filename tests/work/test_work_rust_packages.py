"""An issue gets its Rust crates, from the plan to the pull request."""

from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_cargo import Crate, FakeCargo, FakeCrates
from fake_dependencies import NEEDS_HTTPX, approved, implements, says, work
from fake_github import FakeGitHub
from helpers import FakeAgentRuns, StoredPlan, commit_file, git

from wonka import environment
from wonka.dependencies import crates
from wonka.lockfiles.rust import parse_lock
from wonka.toolchain import Toolchain

REGEX = Crate("regex", "1.10.0")
MEMCHR = Crate("memchr", "2.7.0", files=("build.rs",))
NEEDS_REGEX = (
    NEEDS_HTTPX.replace("httpx", "regex")
    .replace("Version: >=0.28", "Version: 1.10")
    .replace("Folder: .", "Folder: core")
)
MANIFEST = '[workspace]\nmembers = ["crates/*"]\n[package]\nname = "core"\n'
LOCK = 'version = 4\n\n[[package]]\nname = "core"\nversion = "0.0.0"\n'


@pytest.fixture
def rust_installs() -> list[list[str]]:
    """The crates of each install of the Rust folder."""
    return []


@pytest.fixture
def cargo_runs(
    installs: list[str],
    rust_installs: list[list[str]],
    origin: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> FakeCargo:
    seed = tmp_path / "seed"
    commit_file(seed, ".gitignore", "target/\n")
    commit_file(seed, "core/Cargo.toml", MANIFEST)
    commit_file(seed, "core/Cargo.lock", LOCK)
    commit_file(seed, "core/crates/one/Cargo.toml", '[package]\nname = "one"\n')
    git(seed, "push", str(origin), "main")
    python = environment.sandbox.install

    def install(
        repository: Path,
        image: str,
        command: list[str],
        toolchain: Toolchain,
        timeout: int,
    ) -> CompletedProcess[str]:
        if toolchain.folder != "core":
            return python(repository, image, command, toolchain, timeout)
        lock = (repository / "core/Cargo.lock").read_text(encoding="utf-8")
        rust_installs.append(sorted(package.name for package in parse_lock(lock)))
        return CompletedProcess(command, 0, "", "")

    fake = FakeCargo([REGEX, MEMCHR], otherwise=install)
    monkeypatch.setattr(environment.sandbox, "install", fake)
    monkeypatch.setattr("wonka.apply.dependencies.known_reports", lambda packages: [])
    return fake


@pytest.fixture
def registry_answers(monkeypatch: pytest.MonkeyPatch) -> FakeCrates:
    fake = FakeCrates()
    fake.publish(REGEX)
    fake.publish(MEMCHR)
    monkeypatch.setattr(crates, "releases", fake.releases)
    monkeypatch.setattr(crates, "versions", fake.versions)
    return fake


def test_a_crate_the_plan_asks_for_is_resolved_checked_and_installed(
    labelled: StoredPlan,
    cargo_runs: FakeCargo,
    rust_installs: list[list[str]],
    registry_answers: FakeCrates,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    agent_runs.script = [lambda tools: NEEDS_REGEX]
    implements(agent_runs)

    assert work() == 0

    # The base branch's own files give the packages of the workspace.
    assert "core/crates/one/Cargo.toml" in cargo_runs.seen
    assert rust_installs == [[], ["memchr", "regex"]]
    clone = labelled.parent / "repo"
    assert 'regex = "1.10"' in (clone / "core/Cargo.toml").read_text("utf-8")
    body = github.created[0]["body"]
    assert "- `memchr` `2.7.0` in `core/Cargo.lock`: added, approved" in body


def test_a_crate_that_fails_its_checks_waits_for_a_person(
    labelled: StoredPlan,
    cargo_runs: FakeCargo,
    rust_installs: list[list[str]],
    registry_answers: FakeCrates,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    yanked = Crate("memchr", "2.8.0", files=("build.rs",))
    registry_answers.publish(yanked, yanked=True)
    cargo_runs.gains = [REGEX, yanked]
    agent_runs.script = [lambda tools: NEEDS_REGEX]

    assert work() == 0

    assert rust_installs == []
    (row,) = [line for line in github.status().splitlines() if "| `memchr`" in line]
    assert " | yes | " in row
    assert "```text\n/wonka allow withdrawn\n```" in github.status()
    says(github, 101, "/wonka allow withdrawn")
    implements(agent_runs)
    assert work() == 0
    assert approved(labelled)
    assert rust_installs[-1] == ["memchr", "regex"]

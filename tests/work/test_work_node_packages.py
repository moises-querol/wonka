"""An issue gets its Node packages, from the plan to the pull request."""

from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_dependencies import NEEDS_HTTPX, approved, implements, says, work
from fake_github import FakeGitHub
from fake_npm import FakeNpm, FakeNpmRegistry, Release, text
from helpers import FakeAgentRuns, StoredPlan, commit_file, git

from wonka import environment
from wonka.dependencies import npm
from wonka.toolchain import Toolchain

ODD = Release("is-odd", "3.0.1")
NUMBER = Release("is-number", "6.0.0")
NEEDS_ODD = (
    NEEDS_HTTPX.replace("httpx", "is-odd")
    .replace("Version: >=0.28", "Version: ^3")
    .replace("Folder: .", "Folder: web")
)
MANIFEST = {"name": "web", "version": "1.0.0", "scripts": {"test": "node --test"}}
LOCK = {"name": "web", "lockfileVersion": 3, "packages": {"": {"name": "web"}}}


@pytest.fixture
def node_installs() -> list[list[str]]:
    """The packages of each install of the Node folder."""
    return []


@pytest.fixture
def npm_runs(
    installs: list[str],
    node_installs: list[list[str]],
    origin: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> FakeNpm:
    seed = tmp_path / "seed"
    commit_file(seed, ".gitignore", "node_modules/\n")
    commit_file(seed, "web/package.json", text(MANIFEST))
    commit_file(seed, "web/package-lock.json", text(LOCK))
    git(seed, "push", str(origin), "main")
    python = environment.sandbox.install

    def install(
        repository: Path,
        image: str,
        command: list[str],
        toolchain: Toolchain,
        timeout: int,
    ) -> CompletedProcess[str]:
        if toolchain.folder != "web":
            return python(repository, image, command, toolchain, timeout)
        lock = json.loads((repository / "web/package-lock.json").read_text("utf-8"))
        node_installs.append(sorted(filter(None, lock["packages"])))
        (repository / "web/node_modules").mkdir(exist_ok=True)
        return CompletedProcess(command, 0, "", "")

    fake = FakeNpm([ODD, NUMBER], otherwise=install)
    monkeypatch.setattr(environment.sandbox, "install", fake)
    monkeypatch.setattr("wonka.apply.dependencies.known_reports", lambda packages: [])
    return fake


@pytest.fixture
def registry_answers(monkeypatch: pytest.MonkeyPatch) -> FakeNpmRegistry:
    fake = FakeNpmRegistry()
    fake.publish(ODD)
    fake.publish(NUMBER)
    monkeypatch.setattr(npm, "releases", fake.releases)
    return fake


def test_a_package_the_plan_asks_for_is_resolved_checked_and_installed(
    labelled: StoredPlan,
    npm_runs: FakeNpm,
    node_installs: list[list[str]],
    registry_answers: FakeNpmRegistry,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry_answers.publish(NUMBER, scripts={"postinstall": "node x.js"})
    agent_runs.script = [lambda tools: NEEDS_ODD]
    implements(agent_runs)

    assert work() == 0

    assert npm_runs.commands[0][-2:] == ["--", "is-odd@^3"]
    assert node_installs == [[], [NUMBER.location, ODD.location]]
    clone = labelled.parent / "repo"
    manifest = json.loads((clone / "web/package.json").read_text(encoding="utf-8"))
    assert manifest == MANIFEST | {"dependencies": {"is-odd": "^3"}}
    body = github.created[0]["body"]
    assert "- `is-number` `6.0.0` in `web/package-lock.json`: added, approved" in body


def test_a_package_that_fails_its_checks_waits_for_a_person(
    labelled: StoredPlan,
    npm_runs: FakeNpm,
    node_installs: list[list[str]],
    registry_answers: FakeNpmRegistry,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
) -> None:
    registry_answers.publish(ODD, scripts={"install": "node x.js"})
    npm_runs.gains[1].locked = {"resolved": "https://npm.example/x.tgz"}
    agent_runs.script = [lambda tools: NEEDS_ODD]

    assert work() == 0

    assert node_installs == []
    (row,) = [line for line in github.status().splitlines() if "| `is-odd`" in line]
    assert " | yes | " in row
    command = "/wonka allow no_hash other_source unknown_code bad_date"
    assert f"```text\n{command}\n```" in github.status()
    says(github, 101, command)
    implements(agent_runs)
    assert work() == 0
    assert approved(labelled)
    assert node_installs[-1] == [NUMBER.location, ODD.location]

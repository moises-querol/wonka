"""An issue gets its Python packages, from the plan to the pull request."""

from __future__ import annotations

from pathlib import Path

import pytest
from fake_dependencies import (
    BASE,
    GHSA,
    MUCH_LATER,
    NEEDS_HTTPX,
    approved,
    implements,
    report,
    says,
    work,
)
from fake_github import FakeGitHub
from fake_uv import FakePypi, FakeUv, Pin
from helpers import FakeAgentRuns, StoredPlan, commit_file, git

from wonka import environment
from wonka.dependencies import pypi
from wonka.dependencies.osv import Report

HTTPX, H11 = Pin("httpx", "0.28.1"), Pin("h11", "0.16.0")
LOCKED = BASE + HTTPX.entry() + H11.entry()


@pytest.fixture
def uv(
    installs: list[str], origin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> FakeUv:
    """uv in the sandbox, where `installs` still notes each real install."""
    seed = tmp_path / "seed"
    commit_file(seed, "pyproject.toml", '[project]\nname = "app"\nversion = "1"\n')
    git(seed, "push", str(origin), "main")
    fake = FakeUv([HTTPX, H11], otherwise=environment.sandbox.install)
    monkeypatch.setattr(environment.sandbox, "install", fake)
    return fake


@pytest.fixture
def registry_answers(monkeypatch: pytest.MonkeyPatch) -> FakePypi:
    fake = FakePypi(
        {"httpx/0.28.1": HTTPX.listed(), "h11/0.16.0": H11.listed()},
    )
    monkeypatch.setattr(pypi, "releases", fake.releases)
    return fake


@pytest.mark.usefixtures("registry_answers")
def test_a_package_the_plan_asks_for_is_resolved_checked_and_installed(
    labelled: StoredPlan,
    uv: FakeUv,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("wonka.apply.dependencies.known_reports", lambda packages: [])
    agent_runs.script = [lambda tools: NEEDS_HTTPX]
    implements(agent_runs)

    assert work() == 0

    assert uv.commands[0][-2:] == ["--", "httpx>=0.28"]
    assert installs == [BASE, LOCKED]
    clone = labelled.parent / "repo"
    assert (clone / "uv.lock").read_text(encoding="utf-8") == LOCKED
    assert not (labelled.parent / "resolving").exists()
    assert (
        "- `h11` `0.16.0` in `uv.lock`: added, approved automatically"
        in (github.created[0]["body"])
    )


def test_failed_checks_wait_for_a_person_who_accepts_them_by_name(
    labelled: StoredPlan,
    uv: FakeUv,
    registry_answers: FakePypi,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "wonka.apply.dependencies.known_reports",
        lambda packages: list(packages) and [report("httpx", "0.28.1", GHSA)],
    )
    registry_answers.answers["h11/0.16.0"] = H11.listed(yanked=True)
    agent_runs.script = [lambda tools: NEEDS_HTTPX]

    assert work() == 0

    assert installs == []
    shown = f"/wonka allow withdrawn {GHSA}"
    assert f"```text\n{shown}\n```" in github.status()
    says(github, 101, shown)
    implements(agent_runs)
    assert work() == 0
    assert approved(labelled)
    assert installs == [BASE, LOCKED]


SOURCE = Pin("docopt", "0.6.2", ("sdist.tar.gz",))
NEEDED = Pin("needed", "1", needed_by="docopt")
ACCEPTED = "/wonka allow needs_build no_wheel"


def builds(uv: FakeUv) -> int:
    return sum(command[1] == "pip" for command in uv.commands)


def test_a_package_is_built_for_the_list_only_once_a_person_accepts_it(
    labelled: StoredPlan,
    uv: FakeUv,
    registry_answers: FakePypi,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("wonka.apply.dependencies.known_reports", lambda packages: [])
    uv.gains = [SOURCE, NEEDED]
    registry_answers.answers |= {
        "docopt/0.6.2": SOURCE.listed(),
        "needed/1": NEEDED.listed(yanked=True),
    }
    agent_runs.script = [lambda tools: NEEDS_HTTPX]

    assert work() == 0
    assert "its build code runs in the sandbox, with a network" in github.status()
    assert f"```text\n{ACCEPTED}\n```" in github.status()

    says(github, 101, "/wonka allow needs_build")
    assert work() == 0
    assert builds(uv) == 0

    says(github, 102, ACCEPTED, at=MUCH_LATER)
    assert work() == 0
    assert builds(uv) == 1
    assert installs == []
    assert not approved(labelled)
    assert "```text\n/wonka allow withdrawn\n```" in github.status()
    assert "needs_build" not in github.status().split("**Failed checks:**")[1]

    says(github, 103, "/wonka allow withdrawn", at="2026-03-01T00:00:00Z")
    implements(agent_runs)
    assert work() == 0
    assert installs == [BASE, BASE + SOURCE.entry() + NEEDED.entry()]
    body = github.created[0]["body"]
    assert "`needs_build` on `docopt` `0.6.2`: accepted by `maintainer`" in body


def test_a_package_that_needs_nothing_more_goes_on_after_its_build(
    labelled: StoredPlan,
    uv: FakeUv,
    registry_answers: FakePypi,
    installs: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("wonka.apply.dependencies.known_reports", lambda packages: [])
    uv.gains = [SOURCE]
    registry_answers.answers["docopt/0.6.2"] = SOURCE.listed()
    agent_runs.script = [lambda tools: NEEDS_HTTPX]
    assert work() == 0

    says(github, 101, ACCEPTED)
    implements(agent_runs)
    assert work() == 0

    assert builds(uv) == 1
    assert approved(labelled)
    assert installs == [BASE, BASE + SOURCE.entry()]


def test_a_report_after_the_acceptance_stops_the_build(
    labelled: StoredPlan,
    uv: FakeUv,
    registry_answers: FakePypi,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found: list[Report] = []
    monkeypatch.setattr(
        "wonka.apply.dependencies.known_reports", lambda packages: list(found)
    )
    uv.gains = [SOURCE]
    registry_answers.answers["docopt/0.6.2"] = SOURCE.listed()
    agent_runs.script = [lambda tools: NEEDS_HTTPX]
    assert work() == 0

    found.append(report("docopt", "0.6.2", GHSA))
    says(github, 101, ACCEPTED)
    assert work() == 0

    assert builds(uv) == 0
    assert not approved(labelled)
    assert f"```text\n/wonka allow {GHSA}\n```" in github.status()

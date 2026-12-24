"""A repository's submodules: what agents are told, and what stops an issue."""

from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub
from helpers import FakeAgentRuns, StoredPlan, fenced, git, read_log, verdict, writes

from wonka import cli
from wonka.apply import rounds
from wonka.git import Repository
from wonka.plan import command as plan_command
from wonka.toolchain import Toolchain

LIB = "vendor/lib"
INTRO = "These paths are git submodules"


@pytest.fixture
def submodule(origin: Path, tmp_path: Path) -> None:
    """Give the base branch a submodule."""
    path = Repository.clone(str(origin), tmp_path / "pointer-seed").path
    entry = f"160000,{git(path, 'rev-parse', 'HEAD')},{LIB}"
    git(path, "update-index", "--add", "--cacheinfo", entry)
    git(path, "commit", "--message", "Add lib")
    git(path, "push", "origin", "HEAD:main")


def carry_out(planned_issue: str, agent_runs: FakeAgentRuns, tmp_path: Path) -> None:
    assert cli.main(["plan", planned_issue]) == 0
    plan = StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]
    assert cli.main(["apply", str(plan)]) == 0


def test_every_agent_is_told_of_the_submodules_and_the_work_is_published(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    submodule: None,
    origin: Path,
    tmp_path: Path,
) -> None:
    carry_out(planned_issue, agent_runs, tmp_path)

    assert len(agent_runs.requests) == 4
    for request in agent_runs.requests:
        section = request[request.index(INTRO) :]
        assert "read-only and their content is not checked out" in section
        assert fenced(section, "changed_files") == f"- {LIB}"
    planning, *others = agent_runs.requests
    assert "Never plan an edit inside one" in planning
    assert "`## For a person`" in planning
    assert all("Never plan an edit" not in request for request in others)
    branches = git(origin, "branch", "--format=%(refname:short)").split()
    assert len(branches) == 2


def test_without_submodules_the_requests_do_not_mention_them(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    tmp_path: Path,
) -> None:
    carry_out(planned_issue, agent_runs, tmp_path)

    assert all("submodule" not in request for request in agent_runs.requests)


def test_a_plan_over_several_repositories_names_each_submodules_folder(
    submodule: None, origin: Path, tmp_path: Path
) -> None:
    clone = Repository.clone(str(origin), tmp_path / "clone")

    section = plan_command._submodules({"acme/app": clone, "acme/web": clone})

    listed = f"- acme/app/{LIB}\n- acme/web/{LIB}"
    assert fenced(section, "changed_files") == listed


@pytest.mark.parametrize("leaves", ["file", "repository"])
def test_a_test_run_that_leaves_one_stops_the_issue_unpublished(
    submodule: None,
    plan: Path,
    origin: Path,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    leaves: str,
) -> None:
    def suite(
        repository: Path, toolchain: Toolchain, test: str, timeout: int
    ) -> CompletedProcess[str]:
        if leaves == "file":
            (repository / LIB / "new.txt").write_text("text\n", encoding="utf-8")
        else:
            git(repository, "init", "tool")
        return CompletedProcess([], 0, "", "")

    monkeypatch.setattr(rounds, "run_test_suite", suite)
    agent_runs.script = [writes("feature.py"), verdict()]

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    named = f"{LIB}: files" if leaves == "file" else "tool: an untracked git"
    assert named in capsys.readouterr().err
    assert git(origin, "branch", "--format=%(refname:short)") == "main"
    log = read_log(plan)
    assert log["status"] == "failed"
    assert named in log["runs"][-1]["error"]
    assert len(agent_runs.requests) == 1

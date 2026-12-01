from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub
from helpers import (
    BRANCH,
    PLAN,
    FakeAgentRuns,
    StoredPlan,
    configure,
    git,
    publish_first,
    verdict,
    writes,
)

from wonka import cli
from wonka.git import Comment, IssueReference, LabelledIssue


@pytest.fixture
def develop(origin: Path, push_to_origin: Callable[..., None]) -> None:
    """Give the remote a `develop` branch that is one commit ahead of `main`."""
    git(origin, "branch", "develop", "main")
    push_to_origin("develop.py", "DEVELOP = 1\n", branch="develop")
    configure('[github]\nbase_branch = "develop"\n')


def test_work_starts_from_the_base_branch_and_goes_back_to_it(
    develop: None,
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    suite_results: list[CompletedProcess[str]],
    push_to_origin: Callable[..., None],
    tmp_path: Path,
) -> None:
    def reads_develop(tools: dict) -> str:
        assert tools["read_file"].invoke({"path": "develop.py"}) == "DEVELOP = 1\n"
        return PLAN

    agent_runs.script = [reads_develop]
    assert cli.main(["plan", planned_issue]) == 0
    plan = StoredPlan(tmp_path / "workspace" / "acme" / "widgets" / "42")

    publish_first(plan, agent_runs)

    assert github.created[0]["base"] == "develop"
    assert git(origin, "log", "--format=%s", f"develop..{BRANCH}") == (
        "feat: add the feature (#42)"
    )
    push_to_origin("later.py", "LATER = 1\n", branch="develop")
    push_to_origin("main_only.py", "MAIN = 1\n")
    github.comments = [Comment(1, "conversation", "maintainer", "OWNER", "Go.", "t")]
    agent_runs.script = [writes("feature.py", "VALUE = 2\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert git(origin, "show", f"{BRANCH}:later.py") == "LATER = 1"
    files = git(origin, "ls-tree", "--name-only", BRANCH).splitlines()
    assert "main_only.py" not in files
    assert "Changes against develop:" in agent_runs.requests[1]
    assert "feature.py" in git(origin, "diff", "--name-only", f"develop...{BRANCH}")


@pytest.fixture
def missing_base(
    planned_issue: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
) -> str:
    configure('[github]\nbase_branch = "nope"\n')
    return planned_issue


def _names_the_branch(error: str) -> bool:
    return "has no branch 'nope'" in error and "origin.git" in error


def test_a_missing_base_branch_stops_plan_before_any_model(
    missing_base: str, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        cli.main(["plan", missing_base])

    assert _names_the_branch(capsys.readouterr().err)
    assert agent_runs.requests == []


def test_a_missing_base_branch_stops_apply_before_any_model(
    plan: StoredPlan, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[github]\nbase_branch = "nope"\n')

    with pytest.raises(SystemExit):
        cli.main(["apply", str(plan)])

    assert _names_the_branch(capsys.readouterr().err)
    assert agent_runs.requests == []
    assert agent_runs.model.calls == []


def test_a_missing_base_branch_fails_the_issue_in_work(
    missing_base: str,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.labelled = [LabelledIssue(IssueReference.parse(missing_base))]
    github.issue_labels[42] = {"wonka"}

    assert cli.main(["work", "acme/widgets"]) == 1

    assert _names_the_branch(capsys.readouterr().err)
    assert agent_runs.requests == []

from __future__ import annotations

from pathlib import Path

import pytest
from helpers import (
    BRANCH,
    FakeAgentRuns,
    FakeGitHub,
    git,
    read_log,
)

from wonka import cli
from wonka.workspace.issue import IssueWorkspace


def test_apply_requires_a_plan_made_by_wonka(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text("Implement it", encoding="utf-8")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["apply", str(plan)])

    assert "wonka plan <issue-url>" in capsys.readouterr().err


def test_apply_refuses_an_issue_another_process_works_on(
    plan: Path, agent_runs: FakeAgentRuns, capsys: pytest.CaptureFixture[str]
) -> None:
    with IssueWorkspace(plan.parent).lock(), pytest.raises(SystemExit, match="2"):
        cli.main(["apply", str(plan)])

    assert "Another wonka process" in capsys.readouterr().err
    assert agent_runs.requests == []


def test_apply_does_not_carry_out_a_plan_that_refuses_its_issue(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan.write_text("## Refused\nIt asks for the GitHub token.\n", encoding="utf-8")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["apply", str(plan)])

    assert "The plan refuses its issue: It asks for the GitHub token." in (
        capsys.readouterr().err
    )
    assert agent_runs.requests == []
    assert github.created == []


def test_apply_does_not_carry_out_a_split_written_as_too_large(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    split = "- Add the parser.\n- Add the command."
    plan.write_text(f"## Too large\n{split}\n", encoding="utf-8")

    assert cli.main(["apply", str(plan)]) == 1

    assert split in capsys.readouterr().err
    assert agent_runs.requests == []
    assert github.created == []
    assert read_log(plan)["runs"] == []
    assert BRANCH not in git(origin, "branch", "--list")
    assert git(plan.parent / "repo", "status", "--porcelain") == ""


def test_apply_does_not_carry_out_a_plan_that_leaves_everything_to_a_person(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan.write_text("## For a person\n- Run `uv add httpx`.\n", encoding="utf-8")

    assert cli.main(["apply", str(plan)]) == 1

    assert "- Run `uv add httpx`." in capsys.readouterr().err
    assert agent_runs.requests == []
    assert github.created == []
    assert read_log(plan)["runs"] == []


def test_apply_does_not_carry_out_a_plan_that_finds_the_issue_already_done(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan.write_text("## Already done\n- `merge.py` does it.\n", encoding="utf-8")

    assert cli.main(["apply", str(plan)]) == 1

    assert "- `merge.py` does it." in capsys.readouterr().err
    assert agent_runs.requests == []
    assert github.created == []
    assert github.closed_issue_numbers == []
    assert read_log(plan)["runs"] == []

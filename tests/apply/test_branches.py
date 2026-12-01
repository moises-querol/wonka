from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import (
    BRANCH,
    FakeAgentRuns,
    StoredPlan,
    configure,
    git,
    publish_first,
    read_log,
    verdict,
    writes,
)

from wonka import cli
from wonka.apply.command import branch_name
from wonka.git import Comment


def test_an_existing_branch_for_the_issue_is_reused_and_pulled(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    git(origin, "branch", "wonka/42-old-title", "main")
    push_to_origin("remote.py", "REMOTE = 1\n", branch="wonka/42-old-title")
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["branch"] == "wonka/42-old-title"
    assert github.created[0]["branch"] == "wonka/42-old-title"
    assert git(origin, "show", "wonka/42-old-title:remote.py") == "REMOTE = 1"
    assert git(origin, "show", "wonka/42-old-title:feature.py") == "VALUE = 1"


def test_a_branch_outside_the_prefix_is_left_to_its_owner(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    git(origin, "branch", "42-someones-work", "main")
    push_to_origin("theirs.py", "THEIRS = 1\n", branch="42-someones-work")
    theirs = git(origin, "rev-parse", "42-someones-work")
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["branch"] == BRANCH
    assert git(origin, "rev-parse", "42-someones-work") == theirs
    assert "theirs.py" not in git(origin, "ls-tree", "--name-only", BRANCH)


def test_the_prefix_of_new_branches_can_be_configured(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    origin: Path,
) -> None:
    configure('[github]\nbranch_prefix = "bot/"\n')
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert read_log(plan)["branch"] == "bot/42-add-a-feature"
    assert git(origin, "show", "bot/42-add-a-feature:feature.py") == "VALUE = 1"


def test_the_branch_is_rebased_onto_new_default_branch_commits(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    origin: Path,
    push_to_origin: Callable[..., None],
) -> None:
    publish_first(plan, agent_runs)
    push_to_origin("upstream.py", "UPSTREAM = 1\n")
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename.", "t")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert git(origin, "show", f"{BRANCH}:upstream.py") == "UPSTREAM = 1"
    assert git(origin, "show", f"{BRANCH}:feature.py") == "RENAMED = 1"
    people = git(origin, "log", "--format=%an / %cn", f"main..{BRANCH}")
    assert set(people.splitlines()) == {"wonka[bot] / wonka[bot]"}


def test_a_rebase_left_by_an_interrupted_call_is_aborted_and_the_call_goes_on(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    publish_first(plan, agent_runs)
    github.checks_ran_on(read_log(plan)["head_commit"])
    push_to_origin("upstream.py", "UPSTREAM = 1\n")
    clone = plan.parent / "repo"
    with pytest.raises(subprocess.CalledProcessError):
        git(clone, "rebase", "--exec", "false", "HEAD~1")
    capsys.readouterr()

    assert cli.main(["apply", str(plan)]) == 0

    assert not (clone / ".git" / "rebase-merge").exists()
    assert git(clone, "branch", "--show-current") == BRANCH
    assert (clone / "upstream.py").is_file()
    assert "Nothing to do. Pull request:" in capsys.readouterr().out


def test_branch_name_comes_from_the_issue_number_and_title() -> None:
    assert (
        branch_name("wonka/42-", "Add git: clone & push!")
        == "wonka/42-add-git-clone-push"
    )
    assert branch_name("wonka/7-", "???") == "wonka/7-issue"
    assert len(branch_name("wonka/1-", "word " * 40)) <= len("wonka/") + 52
    assert not branch_name("wonka/1-", "word " * 40).endswith("-")

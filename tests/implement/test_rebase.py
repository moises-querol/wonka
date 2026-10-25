from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from helpers import (
    BRANCH,
    FakeAgentRuns,
    FakeGitHub,
    configure,
    fenced,
    git,
    publish_first,
    read_log,
    subjects,
    verdict,
    writes,
)

from wonka import cli
from wonka.git import Comment

RESOLVED = "VALUE = 9\nOTHER = 1\n"


@pytest.fixture
def conflicted(
    plan: Path, agent_runs: FakeAgentRuns, push_to_origin: Callable[..., None]
) -> Path:
    """A published plan whose branch now conflicts with the default branch."""
    publish_first(plan, agent_runs)
    push_to_origin("feature.py", "VALUE = 9\n")
    agent_runs.forget()
    return plan


def test_conflicts_with_the_default_branch_are_resolved_checked_and_pushed(
    conflicted: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    agent_runs.script = [
        writes("feature.py", RESOLVED, "Kept both values."),
        lambda tools: "Nothing broke.",
        verdict(),
    ]

    assert cli.main(["implement", str(conflicted)]) == 0

    rebase_request, round_request, _ = agent_runs.requests
    assert rebase_request.startswith("Rebasing the branch onto the default branch")
    assert fenced(rebase_request, "changed_files") == "- feature.py"
    assert "+VALUE = 1" in fenced(rebase_request, "diff")
    assert (
        "any change of the commit you had to adapt or drop.\n"
        in agent_runs.created[0]["system_prompt"]
    )
    assert round_request.startswith(
        "The plan is implemented and its pull request is open. The branch was "
        "just rebased"
    )
    history = json.loads(fenced(round_request, "audit_log"))
    assert {key: history["rounds"][-1][key] for key in ("run", "round", "report")} == {
        "run": 2,
        "round": "rebase",
        "report": "Kept both values.",
    }
    assert git(origin, "show", f"{BRANCH}:feature.py") == RESOLVED.strip()
    git(origin, "merge-base", "--is-ancestor", "main", BRANCH)
    assert len(github.created) == 1
    run = read_log(conflicted)["runs"][1]
    assert (run["trigger"], run["outcome"]) == ("conflicts", "published")
    assert [
        (step["files"], step["attempt"], step["resolved"], step["report"])
        for step in run["rebase"]
    ] == [(["feature.py"], 1, True, "Kept both values.")]
    assert "refactor" not in run


def test_conflict_markers_left_behind_get_another_attempt(
    conflicted: Path, agent_runs: FakeAgentRuns
) -> None:
    agent_runs.script = [
        lambda tools: "Tried.",
        writes("feature.py", RESOLVED),
        lambda tools: "Nothing broke.",
        verdict(),
    ]

    assert cli.main(["implement", str(conflicted)]) == 0

    assert "An earlier attempt left conflict markers" not in agent_runs.requests[0]
    assert "An earlier attempt left conflict markers" in agent_runs.requests[1]
    steps = read_log(conflicted)["runs"][1]["rebase"]
    assert [(step["attempt"], step["resolved"]) for step in steps] == [
        (1, False),
        (2, True),
    ]


def test_conflicts_that_stay_unresolved_fail_the_run_and_leave_the_branch(
    conflicted: Path,
    agent_runs: FakeAgentRuns,
    origin: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[implement]\nmax_rounds = 2\n")
    pushed = git(origin, "rev-parse", BRANCH)
    agent_runs.script = [lambda tools: "Tried.", lambda tools: "Tried again."]

    assert cli.main(["implement", str(conflicted)]) == 1

    assert (
        "The conflicts of 'feat: add the feature (#42)' with the default branch "
        "are still unresolved in: feature.py."
    ) in capsys.readouterr().err
    assert len(agent_runs.requests) == 2
    assert git(origin, "rev-parse", BRANCH) == pushed
    clone = conflicted.parent / "repo"
    assert not (clone / ".git" / "rebase-merge").exists()
    assert (clone / "feature.py").read_text() == "VALUE = 1\n"
    log = read_log(conflicted)
    assert log["status"] == "failed"
    run = log["runs"][1]
    assert (run["outcome"], run["rounds"]) == ("failed", [])
    assert [step["resolved"] for step in run["rebase"]] == [False, False]


def test_conflicts_are_resolved_before_review_comments_are_addressed(
    conflicted: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename it.", "t1")
    ]
    agent_runs.script = [
        writes("feature.py", RESOLVED),
        writes("feature.py", "RENAMED = 9\n"),
        verdict(),
    ]

    assert cli.main(["implement", str(conflicted)]) == 0

    assert agent_runs.requests[1].startswith("The plan is implemented and its pull")
    assert "Rename it." in agent_runs.requests[1]
    assert subjects(origin)[0] == "fix: address review comments (#42)"
    run = read_log(conflicted)["runs"][1]
    assert run["trigger"] == "pr_comments"
    assert run["rebase"][0]["resolved"] is True
    assert len(github.replies) == 1

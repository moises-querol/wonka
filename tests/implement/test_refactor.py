from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import (
    BRANCH,
    FakeAgentRuns,
    FakeGitHub,
    failed,
    fenced,
    git,
    read_log,
    subjects,
    verdict,
    writes,
)
from langchain_core.tools import BaseTool

from wonka import cli, prompts
from wonka.agent import StepLimitError
from wonka.git import Comment
from wonka.implement.publish import REFACTOR_NOTE
from wonka.workspace import audit_log


def test_a_refactor_that_keeps_everything_passing_is_its_own_commit(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    agent_runs.script = [
        writes("feature.py", "VALUE = 1\n"),
        verdict(),
        writes("feature.py", "VALUE = 1  # tidy\n", "Split the function."),
        verdict(),
    ]

    assert cli.main(["implement", str(plan)]) == 0

    assert subjects(origin) == [
        "refactor: clean up the implementation (#42)",
        "feat: add the feature (#42)",
    ]
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 1  # tidy"
    assert git(origin, "show", f"{BRANCH}~1:feature.py") == "VALUE = 1"
    assert github.created[0]["body"] == (
        f"Adds the feature.\n\nCloses #42\n\n{REFACTOR_NOTE}\n\n— wonka[bot]"
    )
    request = agent_runs.requests[2]
    assert fenced(request, "changed_files") == "- feature.py"
    refactorer = agent_runs.created[2]
    assert refactorer["system_prompt"] == prompts.load("refactor.md")
    assert [item.name for item in refactorer["tools"]] == [
        "list_files",
        "read_file",
        "search_files",
        "write_file",
        "edit_file",
        "move_file",
        "delete_file",
        "run_command",
    ]
    log = read_log(plan)
    assert log["head_commit"] == git(origin, "rev-parse", BRANCH)
    entry = log["runs"][0]["refactor"]
    assert entry["outcome"] == "applied"
    assert entry["report"] == "Split the function."
    assert entry["tests"]["exit_code"] == 0
    assert entry["review"]["passed"] is True
    history = json.loads(audit_log(log))
    assert [(item["round"], item.get("outcome")) for item in history["rounds"]] == [
        (1, None),
        ("refactor", "applied"),
    ]


def test_a_refactor_that_breaks_the_tests_is_reverted_and_the_work_published(
    plan: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    suite_results: list[CompletedProcess[str]],
    origin: Path,
) -> None:
    suite_results.extend(
        [CompletedProcess([], 0, "", ""), failed("broken by refactor")]
    )

    def breaks(tools: dict[str, BaseTool]) -> str:
        writes("feature.py", "BROKEN\n")(tools)
        writes("helper.py", "HELPER = 1\n")(tools)
        return "Moved things."

    agent_runs.script = [writes("feature.py"), verdict(), breaks]

    assert cli.main(["implement", str(plan)]) == 0

    assert subjects(origin) == ["feat: add the feature (#42)"]
    clone = plan.parent / "repo"
    assert (clone / "feature.py").read_text(encoding="utf-8") == "VALUE = 1\n"
    assert not (clone / "helper.py").exists()
    assert REFACTOR_NOTE not in github.created[0]["body"]
    log = read_log(plan)
    assert log["status"] == "pr_open"
    entry = log["runs"][0]["refactor"]
    assert entry["outcome"] == "reverted"
    assert entry["tests"]["output_tail"] == "broken by refactor"
    assert entry["review"] is None


def test_a_refactor_that_leaves_a_criterion_unmet_is_reverted(
    plan: Path, agent_runs: FakeAgentRuns, origin: Path
) -> None:
    agent_runs.script = [
        writes("feature.py"),
        verdict(),
        writes("feature.py", "VALUE = 2\n"),
        verdict(False, "The value is 1", "feature.py sets 2"),
    ]

    assert cli.main(["implement", str(plan)]) == 0

    assert subjects(origin) == ["feat: add the feature (#42)"]
    log = read_log(plan)
    assert log["runs"][0]["refactor"]["outcome"] == "reverted"
    assert log["runs"][0]["refactor"]["review"]["passed"] is False
    assert [verdict["met"] for verdict in log["criteria"]] == [True, True]


def test_a_refactor_cut_short_by_the_step_limit_is_reverted(
    plan: Path, agent_runs: FakeAgentRuns, origin: Path
) -> None:
    def runs_out(tools: dict[str, BaseTool]) -> str:
        writes("feature.py", "HALF DONE\n")(tools)
        raise StepLimitError("out of steps")

    agent_runs.script = [writes("feature.py"), verdict(), runs_out]

    assert cli.main(["implement", str(plan)]) == 0

    assert subjects(origin) == ["feat: add the feature (#42)"]
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 1"
    assert read_log(plan)["runs"][0]["refactor"]["outcome"] == "reverted"


def test_a_refactor_with_nothing_to_change_runs_no_tests_or_review(
    plan: Path,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    origin: Path,
) -> None:
    suite_results.extend([CompletedProcess([], 0, "", ""), failed("must not run")])
    agent_runs.script = [
        writes("feature.py"),
        verdict(),
        lambda tools: "Already clean.",
    ]

    assert cli.main(["implement", str(plan)]) == 0

    assert subjects(origin) == ["feat: add the feature (#42)"]
    assert len(agent_runs.created) == 3
    assert len(suite_results) == 1
    entry = read_log(plan)["runs"][0]["refactor"]
    assert (entry["outcome"], entry["report"]) == ("nothing", "Already clean.")


def test_addressing_review_comments_is_not_followed_by_a_refactor(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    agent_runs.script = [
        writes("feature.py"),
        verdict(),
        lambda tools: "Already clean.",
    ]
    cli.main(["implement", str(plan)])
    agent_runs.forget()
    github.comments = [
        Comment(1, "conversation", "maintainer", "OWNER", "Rename.", "t")
    ]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert len(agent_runs.created) == 2
    assert "refactor" not in read_log(plan)["runs"][1]
    assert subjects(origin)[0] == "fix: address review comments (#42)"


def test_a_refactor_that_died_is_discarded_by_the_next_call(
    plan: Path, agent_runs: FakeAgentRuns, origin: Path
) -> None:
    def dies(tools: dict[str, BaseTool]) -> str:
        writes("feature.py", "HALF DONE\n")(tools)
        writes("helper.py", "HELPER = 1\n")(tools)
        raise RuntimeError("connection lost")

    agent_runs.script = [writes("feature.py"), verdict(), dies]
    with pytest.raises(RuntimeError):
        cli.main(["implement", str(plan)])
    clone = plan.parent / "repo"
    assert (clone / "feature.py").read_text(encoding="utf-8") == "HALF DONE\n"
    assert read_log(plan)["runs"][0]["refactor"]["outcome"] is None

    agent_runs.script = [lambda tools: "Nothing is missing.", verdict()]

    assert cli.main(["implement", str(plan)]) == 0

    assert subjects(origin) == ["feat: add the feature (#42)"]
    assert git(origin, "show", f"{BRANCH}:feature.py") == "VALUE = 1"
    assert not (clone / "helper.py").exists()
    log = read_log(plan)
    assert log["runs"][0]["refactor"]["outcome"] == "reverted"
    assert log["runs"][0]["refactor"]["report"] == "The refactor did not finish."
    assert log["status"] == "pr_open"

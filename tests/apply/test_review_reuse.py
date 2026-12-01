from __future__ import annotations

from pathlib import Path
from typing import Any

from fake_github import FakeGitHub
from helpers import (
    BRANCH,
    FakeAgentRuns,
    Step,
    StoredPlan,
    commit_file,
    git,
    publish_first,
    read_log,
    verdict,
    writes,
)
from langchain.tools import BaseTool
from langchain_core.messages import AIMessage

from wonka import cli
from wonka.agent import StepLimitError
from wonka.git import Comment


def _comment_changes_nothing(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, *reviews: Step
) -> dict[str, Any]:
    github.comments = [Comment(1, "conversation", "me", "OWNER", "Thoughts?", "t1")]
    agent_runs.script = [lambda tools: "Nothing to change.", *reviews]
    assert cli.main(["apply", str(plan)]) == 0
    return read_log(plan)["runs"][-1]["rounds"][-1]


def _reviews(agent_runs: FakeAgentRuns) -> list[str]:
    return [
        request for request in agent_runs.requests if "acceptance criteri" in request
    ]


def test_unchanged_files_keep_the_verdicts_and_still_run_the_tests(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    earlier = read_log(plan)["criteria"]

    entry = _comment_changes_nothing(plan, agent_runs, github)

    assert len(agent_runs.requests) == 1
    assert entry["tests"]["exit_code"] == 0
    assert entry["review"]["reused"] is True
    assert entry["review"]["passed"] is True
    assert entry["review"]["criteria"] == earlier
    assert entry["review"]["usage"] == {}
    assert read_log(plan)["runs"][-1]["outcome"] == "published"


def test_a_moved_base_branch_reviews_only_what_it_brought(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub, origin: Path
) -> None:
    publish_first(plan, agent_runs)
    main_clone = plan.parent / "main-clone"
    git(plan.parent, "clone", str(origin), str(main_clone))
    git(main_clone, "config", "user.email", "a@b")
    git(main_clone, "config", "user.name", "a")
    commit_file(main_clone, "from_main.py", "FROM_MAIN = 1\n")
    git(main_clone, "push", "origin", "HEAD:main")

    entry = _comment_changes_nothing(plan, agent_runs, github, verdict())

    assert "reused" not in entry["review"]
    request = agent_runs.requests[-1]
    assert "FROM_MAIN = 1" in request
    assert "<earlier_verdicts>" in request
    assert "VALUE = 1" not in request.split("<diff>")[-1]
    assert git(origin, "show", f"{BRANCH}:from_main.py") == "FROM_MAIN = 1"


def test_a_changed_file_gets_the_full_review(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [Comment(1, "conversation", "me", "OWNER", "Rename.", "t1")]
    agent_runs.script = [writes("feature.py", "RENAMED = 1\n"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    entry = read_log(plan)["runs"][-1]["rounds"][-1]
    assert "reused" not in entry["review"]
    assert "<earlier_verdicts>" not in agent_runs.requests[-1]


def test_an_amended_plan_gets_the_full_review_of_unchanged_files(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    agent_runs.model.answers["amend.md"] = "add: It is fast"

    def met(tools: dict[str, BaseTool]) -> str | AIMessage | None:
        verdict(criterion="It is fast")(tools)
        return verdict()(tools)

    entry = _comment_changes_nothing(plan, agent_runs, github, met)

    assert "reused" not in entry["review"]
    assert "<earlier_verdicts>" not in agent_runs.requests[-1]
    assert "It is fast" in agent_runs.requests[-1]


def test_a_failed_review_is_never_kept(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [Comment(1, "conversation", "me", "OWNER", "Fix.", "t1")]
    agent_runs.script = [
        writes("feature.py", "BROKEN = 1\n"),
        verdict(met=False),
        lambda tools: "Nothing more to change.",
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    rounds = read_log(plan)["runs"][-1]["rounds"]
    assert [round_["review"]["passed"] for round_ in rounds] == [False, True]
    assert "reused" not in rounds[-1]["review"]


def test_a_round_cut_short_gets_the_full_review(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)

    def runs_out(tools: dict[str, BaseTool]) -> str:
        raise StepLimitError("out of steps")

    entry = _comment_changes_nothing(plan, agent_runs, github)
    assert entry["review"]["reused"] is True
    agent_runs.forget()

    github.comments = [Comment(2, "conversation", "me", "OWNER", "Again?", "t2")]
    agent_runs.script = [runs_out, verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    latest = read_log(plan)["runs"][-1]["rounds"][-1]
    assert "reused" not in latest["review"]

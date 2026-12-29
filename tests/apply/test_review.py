from __future__ import annotations

import json
from typing import Any

import pytest
from fake_github import FakeGitHub
from helpers import (
    FakeAgentRuns,
    StoredPlan,
    configure,
    fenced,
    read_log,
    verdict,
    writes,
)
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool

from wonka import cli
from wonka.agent import AgentProgress, StepLimitError
from wonka.apply import review as review_module
from wonka.apply.review import DIFF_CRITERIA, SECURITY_CRITERION, STANDING_CRITERIA
from wonka.workspace.audit import audit_log


class ReviewRuns:
    """Stand-in for the review's agent: each run records verdicts, then may stop.

    A run is `(verdicts, finishes)`: the criteria it records as met, and
    whether it ends within its steps. Each reports one tool call and usage,
    and a run cut short holds a conversation that reads one file.
    """

    def __init__(self, *runs: tuple[list[str], bool]) -> None:
        self.runs = list(runs)
        self.requests: list[str] = []

    def __call__(
        self,
        *,
        tools: list[BaseTool],
        request: str,
        on_progress: Any,
        **kwargs: object,
    ) -> str:
        self.requests.append(request)
        criteria, finishes = self.runs.pop(0)
        record = next(item for item in tools if item.name == "record_criterion")
        for criterion in criteria:
            record.invoke({"criterion": criterion, "met": True, "evidence": "seen"})
        number = len(self.requests)
        usage = {"input_tokens": number, "output_tokens": 1, "total_tokens": number + 1}
        on_progress(
            AgentProgress(
                [{"tool": "read_file", "path": f"{number}.py"}],
                {"m": usage},
                requests=[{"input": number, "seconds": 1.0}],
                retries=number,
            )
        )
        if not finishes:
            raise StepLimitError(
                "out of steps",
                [
                    HumanMessage(request),
                    AIMessage(
                        "Checking the feature.",
                        tool_calls=[
                            {
                                "name": "read_file",
                                "args": {"path": f"{number}.py"},
                                "id": f"call-{number}",
                            }
                        ],
                    ),
                    ToolMessage(
                        f"contents of {number}.py", tool_call_id=f"call-{number}"
                    ),
                ],
            )
        return "Reviewed."


def test_a_review_at_the_step_limit_is_finished_by_a_second_review(
    plan: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = ["`wonka --help` lists the new command", "**Docs** are updated."]
    reviews = ReviewRuns(
        (["The feature works"], False), ([*others, *STANDING_CRITERIA], True)
    )
    monkeypatch.setattr(review_module, "run_agent", reviews)
    plan.write_text(PLAN_WITH_CRITERIA)
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py")]

    assert cli.main(["apply", str(plan)]) == 0

    first, second = reviews.requests
    assert "step limit" not in first
    asked = second.split("\n\n", 1)[0]
    assert "reached its step or time limit" in asked
    assert asked.splitlines()[1:] == [
        f"- {criterion}" for criterion in [*others, *STANDING_CRITERIA]
    ]
    review = read_log(plan)["runs"][0]["rounds"][0]["review"]
    assert review["passed"] is True
    assert len(review["criteria"]) == 3 + len(STANDING_CRITERIA)
    assert review["tool_calls"] == [
        {"tool": "read_file", "path": "1.py"},
        {"tool": "read_file", "path": "2.py"},
    ]
    assert review["usage"] == {
        "m": {"input_tokens": 3, "output_tokens": 2, "total_tokens": 5}
    }
    assert review["requests"] == [
        {"input": 1, "seconds": 1.0},
        {"input": 2, "seconds": 1.0},
    ]
    assert review["retries"] == 3


def test_a_second_review_gets_the_first_ones_transcript_instead_of_the_audit_log(
    plan: StoredPlan, agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = ["`wonka --help` lists the new command", "**Docs** are updated."]
    reviews = ReviewRuns(
        (["The feature works"], False), ([*others, *STANDING_CRITERIA], True)
    )
    monkeypatch.setattr(review_module, "run_agent", reviews)
    plan.write_text(PLAN_WITH_CRITERIA)
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py")]

    assert cli.main(["apply", str(plan)]) == 0

    first, second = reviews.requests
    assert "<audit_log>" in first
    assert "<transcript>" not in first
    assert "<audit_log>" not in second
    read = fenced(second, "transcript")
    assert "Agent: Checking the feature." in read
    assert "Tool call: read_file(path='1.py')" in read
    assert "Tool result: contents of 1.py" in read
    assert fenced(second, "plan") == fenced(first, "plan")
    assert fenced(second, "diff") == fenced(first, "diff")


@pytest.mark.parametrize("second_finishes", [False, True])
def test_a_review_still_unfinished_after_the_second_one_fails_the_round(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    second_finishes: bool,
) -> None:
    reviews = ReviewRuns((["The feature works"], False), ([], second_finishes))
    monkeypatch.setattr(review_module, "run_agent", reviews)
    plan.write_text(PLAN_WITH_CRITERIA)
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py")]

    assert cli.main(["apply", str(plan)]) == 1

    assert github.created == []
    assert len(reviews.requests) == 2
    log = read_log(plan)
    review = log["runs"][0]["rounds"][0]["review"]
    assert review["passed"] is False
    assert len(review["tool_calls"]) == 2
    evidence = [item["evidence"] for item in review["criteria"] if not item["met"]]
    history = json.loads(audit_log(log))
    unmet = history["rounds"][0]["review"]["criteria"]
    if second_finishes:
        # The plan's two other criteria and every standing one.
        assert evidence == ["The review recorded no verdict on this criterion."] * (
            2 + len(STANDING_CRITERIA)
        )
    else:
        assert evidence == [
            "The review reached its step or time limit twice before recording "
            "all of its verdicts."
        ]
        assert "step or time limit" in unmet[-1]["evidence"]


def test_review_agent_reads_only(plan: StoredPlan, agent_runs: FakeAgentRuns) -> None:
    agent_runs.script = [writes("feature.py"), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    _, reviewer, _ = agent_runs.created
    assert [item.name for item in reviewer["tools"]] == [
        "list_files",
        "read_file",
        "search_files",
        "record_criterion",
    ]


PLAN_WITH_CRITERIA = """\
## Summary
Add a feature.

## Acceptance criteria
- [ ] The feature works
- [x] `wonka --help` lists the
  new command
1. **Docs** are updated.

## Documentation
- README.md
"""


def test_a_review_that_skips_a_required_criterion_does_not_pass(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    def judges_one_criterion(tools: dict[str, BaseTool]) -> str:
        tools["record_criterion"].invoke(
            {"criterion": "The feature works", "met": True, "evidence": "tested"}
        )
        return "Reviewed."

    plan.write_text(PLAN_WITH_CRITERIA)
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py"), judges_one_criterion]

    assert cli.main(["apply", str(plan)]) == 1

    no_verdict = "The review recorded no verdict on this criterion."
    assert read_log(plan)["criteria"] == [
        {"criterion": "The feature works", "met": True, "evidence": "tested"},
        {
            "criterion": "`wonka --help` lists the new command",
            "met": False,
            "evidence": no_verdict,
        },
        {"criterion": "**Docs** are updated.", "met": False, "evidence": no_verdict},
        *(
            {"criterion": standing, "met": False, "evidence": no_verdict}
            for standing in STANDING_CRITERIA
        ),
    ]
    assert github.created == []


def test_a_verdict_on_a_criterion_counts_however_it_is_formatted(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    def judges_every_criterion(tools: dict[str, BaseTool]) -> str:
        for criterion in [
            "the feature works",
            "wonka --help lists the new command",
            "Docs are updated",
            *(f"`{standing.lower()}`." for standing in STANDING_CRITERIA),
        ]:
            tools["record_criterion"].invoke(
                {"criterion": criterion, "met": True, "evidence": "tested"}
            )
        return "Reviewed."

    plan.write_text(PLAN_WITH_CRITERIA)
    agent_runs.script = [writes("feature.py"), judges_every_criterion]

    assert cli.main(["apply", str(plan)]) == 0

    assert [item["met"] for item in read_log(plan)["criteria"]] == [True] * (
        3 + len(STANDING_CRITERIA)
    )
    assert len(github.created) == 1


@pytest.mark.parametrize("skipped", DIFF_CRITERIA)
def test_a_review_that_skips_a_criterion_on_the_diff_does_not_pass(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    skipped: str,
) -> None:
    recorded = [item for item in STANDING_CRITERIA if item != skipped]
    reviews = ReviewRuns((["The feature works", *recorded], True))
    monkeypatch.setattr(review_module, "run_agent", reviews)
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py")]

    assert cli.main(["apply", str(plan)]) == 1

    unmet = [item for item in read_log(plan)["criteria"] if not item["met"]]
    assert unmet == [
        {
            "criterion": skipped,
            "met": False,
            "evidence": "The review recorded no verdict on this criterion.",
        }
    ]
    assert github.created == []


@pytest.mark.parametrize("skipped", DIFF_CRITERIA)
def test_a_second_review_is_asked_for_a_missing_criterion_on_the_diff(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    monkeypatch: pytest.MonkeyPatch,
    skipped: str,
) -> None:
    recorded = [item for item in STANDING_CRITERIA if item != skipped]
    reviews = ReviewRuns((["The feature works", *recorded], False), ([skipped], True))
    monkeypatch.setattr(review_module, "run_agent", reviews)
    configure("[apply]\nmax_rounds = 1\n")
    agent_runs.script = [writes("feature.py")]

    assert cli.main(["apply", str(plan)]) == 0

    asked = reviews.requests[1].split("\n\n", 1)[0]
    assert asked.splitlines()[1:] == [f"- {skipped}"]


def test_criteria_on_the_diff_that_do_not_apply_pass_as_met(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    not_applicable = "Does not apply: the diff only changes a document."

    def nothing_applies(tools: dict[str, BaseTool]) -> str:
        for criterion in ("The feature works", SECURITY_CRITERION):
            tools["record_criterion"].invoke(
                {"criterion": criterion, "met": True, "evidence": "checked"}
            )
        for criterion in DIFF_CRITERIA:
            tools["record_criterion"].invoke(
                {"criterion": criterion, "met": True, "evidence": not_applicable}
            )
        return "Reviewed."

    agent_runs.script = [writes("notes.md", "# Notes\n"), nothing_applies]

    assert cli.main(["apply", str(plan)]) == 0

    recorded = {
        item["criterion"]: (item["met"], item["evidence"])
        for item in read_log(plan)["criteria"]
    }
    assert [recorded[criterion] for criterion in DIFF_CRITERIA] == [
        (True, not_applicable)
    ] * len(DIFF_CRITERIA)
    assert len(github.created) == 1

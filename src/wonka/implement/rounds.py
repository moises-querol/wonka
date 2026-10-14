"""Rounds of implementing, testing, and reviewing one plan."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel

from wonka import prompts
from wonka.agent import AgentProgress, StepLimitError, run_agent
from wonka.git import Comment, Repository
from wonka.implement.requests import audit_log, implementation_request
from wonka.implement.review import review
from wonka.settings import command_timeout, max_iterations, max_rounds
from wonka.tools import repository_tools, run_pytest
from wonka.workspace import IssueLog, IssueWorkspace

OUTPUT_TAIL_CHARS = 4000
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Work:
    """What every round of one `implement` call works with."""

    repository: Repository
    workspace: IssueWorkspace
    log: IssueLog
    plan: str
    comments: Sequence[Comment]
    model: BaseChatModel
    review_model: BaseChatModel

    def report(self) -> str:
        """Return the implementation agent's latest report."""
        return self.workspace.report.read_text(encoding="utf-8")

    def record_model_call(self, purpose: str, usage: dict[str, object]) -> None:
        """Add a model call made outside the agents to the current run."""
        self.log.data["runs"][-1]["model_calls"].append(
            {"purpose": purpose, "usage": usage}
        )
        self.log.save()

    def record(self, entry: dict[str, object], progress: AgentProgress) -> None:
        """Write an agent's tool calls and token usage so far to the log."""
        entry["tool_calls"] = progress.tool_calls
        entry["usage"] = progress.usage
        self.log.save()


def _implement(work: Work, reason: str) -> dict[str, object]:
    """Run the implementation agent for one round and return its log entry."""
    request = implementation_request(
        reason=reason,
        plan=work.plan,
        comments=work.comments,
        changed_files=work.repository.changed_files(),
        history=audit_log(work.log.data),
    )
    entry = work.log.begin_round(reason)
    try:
        entry["report"] = run_agent(
            name="implementation",
            model=work.model,
            system_prompt=prompts.load("implement.md"),
            tools=repository_tools(work.repository.path, command_timeout()),
            request=request,
            max_iterations=max_iterations(),
            on_progress=lambda progress: work.record(entry, progress),
        )
    except StepLimitError:
        # The round's changes are kept; the tests decide what happens next.
        entry["report"] = (
            "The round ended at the step limit before the agent wrote its report."
        )
    work.workspace.report.write_text(entry["report"], encoding="utf-8")
    return entry


def run_tests(work: Work) -> dict[str, object]:
    """Run the full test suite; keep the end of the output when it fails."""
    work.log.set(status="testing")
    try:
        result = run_pytest(work.repository.path, command_timeout())
    except subprocess.TimeoutExpired:
        logger.debug("tests: timed out")
        return {
            "exit_code": None,
            "output_tail": (
                f"pytest did not finish within {command_timeout()} seconds."
            ),
        }
    output = f"{result.stdout}{result.stderr}"
    logger.debug(
        "tests: exit code %d; %s",
        result.returncode,
        (output.strip().splitlines() or ["no output"])[-1],
    )
    return {
        "exit_code": result.returncode,
        "output_tail": output[-OUTPUT_TAIL_CHARS:] if result.returncode else "",
    }


def run_review(work: Work, entry: dict[str, object]) -> list[dict[str, object]]:
    """Run the review agent, log its verdicts in an entry, return the unmet ones."""
    work.log.set(status="reviewing")
    outcome = entry["review"] = {
        "passed": False,
        "criteria": [],
        "tool_calls": [],
        "usage": {},
    }
    verdicts = review(
        model=work.review_model,
        repository=work.repository,
        plan=work.plan,
        history=audit_log(work.log.data),
        max_iterations=max_iterations(),
        on_progress=lambda progress: work.record(outcome, progress),
    )
    unmet = [verdict for verdict in verdicts if not verdict["met"]]
    for verdict in verdicts:
        logger.debug(
            "review: %s: %s (%s)",
            "met" if verdict["met"] else "UNMET",
            verdict["criterion"],
            verdict["evidence"],
        )
    outcome["criteria"] = verdicts
    outcome["passed"] = not unmet
    work.log.set(criteria=verdicts)
    return unmet


def run_rounds(work: Work, trigger: str) -> str | None:
    """Implement, test, and review until everything passes or rounds run out.

    Every agent starts a new conversation and receives the audit log, so it
    knows what earlier rounds and runs did. Returns None on success, otherwise
    a description of what still fails.
    """
    reason = trigger
    failure = ""
    for _ in range(max_rounds()):
        entry = _implement(work, reason)
        entry["tests"] = run_tests(work)
        if entry["tests"]["exit_code"] != 0:
            reason = "test_failures"
            failure = f"The tests still fail:\n{entry['tests']['output_tail']}"
            continue
        unmet = run_review(work, entry)
        if not unmet:
            return None
        reason = "review_failures"
        listing = "\n".join(f"- {verdict['criterion']}" for verdict in unmet)
        failure = f"Acceptance criteria are still unmet:\n{listing}"
    return failure

"""Rounds of implementing, testing, and reviewing one plan."""

from __future__ import annotations

import logging
import subprocess
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from wonka import prompts
from wonka.agent import AgentProgress, StepLimitError
from wonka.environment import run_pytest
from wonka.implement.ci_review import checks_text
from wonka.implement.comments import comments_text
from wonka.implement.review import review
from wonka.implement.work import Work
from wonka.models import ModelFactory
from wonka.settings import command_timeout, max_rounds
from wonka.workspace import Criterion, Review, Round, Tests

OUTPUT_TAIL_CHARS = 4000
logger = logging.getLogger(__name__)
_REASONS = {
    "plan": "Implement the plan below in the repository.",
    "resume": (
        "Earlier work on this plan did not finish. Continue from the "
        "repository's current state; do not start over. The audit log shows "
        "what was done and what still failed."
    ),
    "plan_updated": (
        "The plan changed after the work already in the repository. Bring the "
        "repository in line with the plan below."
    ),
    "pr_comments": (
        "The plan is implemented and its pull request is in review. Address the "
        "review comments below and change nothing else."
    ),
    "ci_failures": (
        "The plan is implemented and its pull request is open, but CI checks "
        "fail on it. Fix the failures below and change nothing else. When one "
        "cannot be fixed in the repository's code, such as a broken workflow, "
        "leave it and say so in your report."
    ),
    "conflicts": (
        "The plan is implemented and its pull request is open. The branch was "
        "just rebased onto the default branch and its conflicts resolved; the "
        "audit log shows how. Fix what the merge broke, so the work still does "
        "what the plan says, and change nothing else."
    ),
    "test_failures": (
        "The full test suite fails after the previous round. Fix the failures; "
        "their output is in the last round of the audit log."
    ),
    "review_failures": (
        "The review of the previous round found acceptance criteria unmet. "
        "Complete them; the verdicts are in the last round of the audit log."
    ),
}


def _request(work: Work, reason: str) -> str:
    """Describe one round of work: why it runs, the plan, and what happened."""
    pieces = [_REASONS[reason], prompts.fence("plan", work.plan)]
    if work.comments:
        pieces.append(f"Review comments to address:\n{comments_text(work.comments)}")
    if work.checks:
        pieces.append(
            "CI checks that fail on the pull request, to fix as well:\n"
            f"{checks_text(work.checks)}"
        )
    changed_files = work.repository.changed_files()
    if changed_files:
        pieces.append(
            "Files already changed against the default branch:\n"
            + prompts.file_list(changed_files)
        )
    pieces.append(work.guidelines)
    pieces.append(work.lessons.section("implement", "review"))
    pieces.append(work.history())
    return "\n\n".join(piece for piece in pieces if piece)


def _implement(work: Work, reason: str) -> Round:
    """Run the implementation agent for one round and return its log entry."""
    request = _request(work, reason)
    entry = work.log.begin_round(reason)
    entry["model"] = work.models["implement"].label
    try:
        report = work.run_agent("implement", "implementation", request, entry)
    except StepLimitError:
        # The round's changes are kept; the tests decide what happens next.
        report = "The round ended at the step limit before the agent wrote its report."
    entry["report"] = report
    work.workspace.report.write_text(report, encoding="utf-8")
    return entry


class _TestsFailedError(Exception):
    """The suite failed while the review ran, so its verdicts would be dropped."""


def _run_tests(work: Work) -> Tests:
    """Run the full test suite; keep the end of the output when it fails.

    It runs beside the review, so it leaves the log to the review's thread.
    """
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


def _review(work: Work, entry: Round, stop: Callable[[], bool]) -> list[Criterion]:
    """Run the review agent, keep its verdicts in an entry, return them.

    `stop` is asked after every step of the agent; when it says yes, the
    review ends with `_TestsFailedError`.
    """
    model = work.models["review"]
    outcome: Review = {
        "model": model.label,
        "passed": False,
        "criteria": [],
        "tool_calls": [],
        "usage": {},
    }
    entry["review"] = outcome

    def progress(update: AgentProgress) -> None:
        work.record(outcome, update)
        if stop():
            raise _TestsFailedError

    verdicts = review(
        model=ModelFactory.create(model),
        repository=work.repository,
        plan=work.plan,
        guidelines=work.guidelines,
        lessons=work.lessons.section("review"),
        history=work.history(),
        max_steps=model.max_agent_steps,
        on_progress=progress,
    )
    unmet = [verdict for verdict in verdicts if not verdict["met"]]
    logger.debug(
        "review: %d of %d criteria met", len(verdicts) - len(unmet), len(verdicts)
    )
    for verdict in unmet:
        logger.debug(
            "review: UNMET: %s (%s)", verdict["criterion"], verdict["evidence"]
        )
    outcome["criteria"] = verdicts
    outcome["passed"] = not unmet
    return verdicts


def test_and_review(work: Work, entry: Round) -> tuple[Tests, list[Criterion]]:
    """Run the full test suite and the review at once; return the unmet criteria.

    The review reads the code, not the test results, so it does not wait for
    them. A failing suite stops the review at its next step; the round then
    keeps no review, as if it had never started, the review's token usage is
    kept among the run's model calls, and no criterion is returned.
    """
    work.log.set(status="testing")
    failed = threading.Event()

    def tests() -> Tests:
        result = _run_tests(work)
        if result["exit_code"] != 0:
            failed.set()
        return result

    with ThreadPoolExecutor(max_workers=1) as pool:
        suite = pool.submit(tests)
        work.log.set(status="reviewing")
        try:
            verdicts = _review(work, entry, failed.is_set)
        except _TestsFailedError:
            verdicts = []
        result = suite.result()
    entry["tests"] = result
    if result["exit_code"] != 0:
        dropped = entry["review"]
        entry["review"] = None
        if dropped:
            work.record_model_call("review", dropped["usage"])
        return result, []
    work.log.set(criteria=verdicts)
    return result, [verdict for verdict in verdicts if not verdict["met"]]


@dataclass(frozen=True)
class Unfinished:
    """What still fails when the rounds end without passing.

    `stalled` says the last round changed no file, so more rounds would most
    likely fail the same way.
    """

    failure: str
    stalled: bool = False


def run_rounds(work: Work, trigger: str) -> Unfinished | None:
    """Implement, test, and review until everything passes or the work stalls.

    Every agent starts a new conversation and receives the audit log, so it
    knows what earlier rounds and runs did. Returns None on success, otherwise
    what still fails. A round that changes no file and does not pass ends the
    rounds early, as do the rounds running out.
    """
    reason = trigger
    failure = ""
    for _ in range(max_rounds()):
        before = work.repository.working_tree()
        entry = _implement(work, reason)
        stalled = work.repository.working_tree() == before
        tests, unmet = test_and_review(work, entry)
        if tests["exit_code"] != 0:
            reason = "test_failures"
            failure = f"The tests still fail:\n{tests['output_tail']}"
        elif unmet:
            reason = "review_failures"
            listing = "\n".join(f"- {verdict['criterion']}" for verdict in unmet)
            failure = f"Acceptance criteria are still unmet:\n{listing}"
        else:
            return None
        if stalled:
            logger.debug(
                "round %d: changed no file, so the rounds stop", entry["round"]
            )
            return Unfinished(failure, stalled=True)
    return Unfinished(failure)

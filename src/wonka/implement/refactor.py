"""Refactor finished work without changing what it does."""

from __future__ import annotations

import logging

from wonka import prompts
from wonka.agent import StepLimitError, run_agent
from wonka.implement.requests import audit_log, refactor_request
from wonka.implement.rounds import Work, run_review, run_tests
from wonka.settings import command_timeout, max_iterations
from wonka.tools import repository_tools

logger = logging.getLogger(__name__)


def _revert(work: Work, entry: dict[str, object], criteria: object) -> bool:
    """Drop the refactor and restore the verdicts of the committed work."""
    work.repository.discard_changes()
    entry["outcome"] = "reverted"
    logger.debug("refactor: reverted")
    work.log.set(criteria=criteria)
    return False


def refactor(work: Work) -> bool:
    """Clean up the committed work; return whether a refactor was committed.

    The work is already committed, tested, and reviewed. The refactor is kept
    only if the tests still pass and every acceptance criterion is still met;
    otherwise the clone goes back to that commit. It gets one attempt and never
    fails the run.
    """
    criteria = work.log.data.get("criteria", [])
    request = refactor_request(
        work.plan, work.repository.changed_files(), audit_log(work.log.data)
    )
    entry = work.log.data["runs"][-1]["refactor"] = {
        "round": "refactor",
        "input": "refactor",
        "outcome": None,
        "tool_calls": [],
        "usage": {},
        "report": "",
        "tests": None,
        "review": None,
    }
    work.log.set(status="refactoring")
    try:
        entry["report"] = run_agent(
            name="refactor",
            model=work.model,
            system_prompt=prompts.load("refactor.md"),
            tools=repository_tools(work.repository.path, command_timeout()),
            request=request,
            max_iterations=max_iterations(),
            on_progress=lambda progress: work.record(entry, progress),
        )
    except StepLimitError:
        # A refactor cut short may be half done, so none of it is kept.
        entry["report"] = "The refactor ended at the step limit."
        return _revert(work, entry, criteria)
    if not work.repository.has_changes():
        entry["outcome"] = "nothing"
        logger.debug("refactor: nothing to change")
        work.log.save()
        return False
    entry["tests"] = run_tests(work)
    if entry["tests"]["exit_code"] != 0 or run_review(work, entry):
        return _revert(work, entry, criteria)
    number = work.log.data["issue"]["number"]
    work.repository.commit(f"refactor: clean up the implementation (#{number})")
    entry["outcome"] = "applied"
    logger.debug("refactor: applied and committed")
    work.log.save()
    return True

"""Refactor finished work without changing what it does."""

from __future__ import annotations

import logging

from wonka import prompts
from wonka.agent import StepLimitError, run_agent
from wonka.git import Repository
from wonka.implement.commit import commit_message
from wonka.implement.rounds import run_review, run_tests
from wonka.implement.work import Work
from wonka.models import ModelFactory
from wonka.settings import command_timeout
from wonka.tools import repository_tools
from wonka.workspace import Criterion, IssueLog, Refactor

logger = logging.getLogger(__name__)


def _revert(
    repository: Repository,
    log: IssueLog,
    entry: Refactor,
    criteria: list[Criterion],
) -> bool:
    """Drop the refactor and restore the verdicts of the committed work."""
    repository.discard_changes()
    entry["outcome"] = "reverted"
    logger.debug("refactor: reverted")
    log.set(criteria=criteria)
    return False


def discard_unfinished(repository: Repository, log: IssueLog) -> None:
    """Drop what a refactor left in the clone when an earlier call died in it.

    The work was committed before that refactor began, so nothing of it is
    lost; left alone, the half-done refactor would be taken for work in
    progress and committed with it.
    """
    runs = log.data["runs"]
    entry = runs[-1].get("refactor") if runs else None
    if entry is None or entry["outcome"] is not None:
        return
    logger.debug("refactor: discarding what an unfinished refactor left behind")
    entry["report"] = entry.get("report") or "The refactor did not finish."
    review = runs[-1]["rounds"][-1]["review"]
    _revert(repository, log, entry, review["criteria"] if review else [])


def refactor(work: Work) -> bool:
    """Clean up the committed work; return whether a refactor was committed.

    The work is already committed, tested, and reviewed. The refactor is kept
    only if the tests still pass and every acceptance criterion is still met;
    otherwise the clone goes back to that commit. It gets one attempt and never
    fails the run.
    """
    criteria = work.log.data.get("criteria", [])
    listing = "\n".join(f"- {name}" for name in work.repository.changed_files())
    sections = [
        "Files this branch changed:\n" + prompts.fence("changed_files", listing),
        "Implementation plan the code carries out:\n"
        + prompts.fence("plan", work.plan),
        work.guidelines,
        work.lessons.section("implement", "review"),
        work.history(),
    ]
    request = "\n\n".join(section for section in sections if section)
    model = work.models["refactor"]
    entry: Refactor = {
        "round": "refactor",
        "input": "refactor",
        "model": model.label,
        "outcome": None,
        "tool_calls": [],
        "usage": {},
        "report": "",
        "tests": None,
        "review": None,
    }
    work.log.data["runs"][-1]["refactor"] = entry
    work.log.set(status="refactoring")
    try:
        entry["report"] = run_agent(
            name="refactor",
            model=ModelFactory.create(model),
            system_prompt=prompts.load("refactor.md"),
            tools=repository_tools(work.repository.path, command_timeout()),
            request=request,
            max_steps=model.max_agent_steps,
            on_progress=lambda progress: work.record(entry, progress),
        )
    except StepLimitError:
        # A refactor cut short may be half done, so none of it is kept.
        entry["report"] = "The refactor ended at the step limit."
        return _revert(work.repository, work.log, entry, criteria)
    if not work.repository.has_changes():
        entry["outcome"] = "nothing"
        logger.debug("refactor: nothing to change")
        work.log.save()
        return False
    entry["tests"] = run_tests(work)
    if entry["tests"]["exit_code"] != 0 or run_review(work, entry):
        return _revert(work.repository, work.log, entry, criteria)
    work.repository.commit(commit_message(work, "refactor", entry["report"]))
    entry["outcome"] = "applied"
    logger.debug("refactor: applied and committed")
    work.log.save()
    return True

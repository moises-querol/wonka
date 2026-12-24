"""Refactor finished work without changing what it does."""

from __future__ import annotations

import logging

from wonka import prompts
from wonka.agent import StepLimitError
from wonka.apply.commit import commit_message
from wonka.apply.review import diff_section
from wonka.apply.rounds import test_and_review
from wonka.apply.work import Work
from wonka.git import Repository
from wonka.workspace.issue import IssueLog
from wonka.workspace.log import Criterion, Refactor

logger = logging.getLogger(__name__)


def _revert(
    repository: Repository,
    log: IssueLog,
    entry: Refactor,
    criteria: list[Criterion],
) -> None:
    """Drop the refactor and restore the verdicts of the committed work."""
    repository.discard_changes()
    entry["outcome"] = "reverted"
    logger.debug("refactor: reverted")
    log.set(criteria=criteria)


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
    work.check_cancelled()
    criteria = work.log.data.get("criteria", [])
    sections = [
        "Files this branch changed:\n"
        + prompts.file_list(work.repository.changed_files()),
        diff_section(work.repository),
        "Implementation plan the code carries out:\n"
        + prompts.fence("plan", work.plan),
        work.submodules,
        work.guidelines,
        work.lessons.section("implement", "review"),
        work.history(),
    ]
    request = prompts.join(sections)
    entry: Refactor = {
        "round": "refactor",
        "input": "refactor",
        "model": work.models["refactor"].label,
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
        entry["report"] = work.run_agent("refactor", "refactor", request, entry)
    except StepLimitError:
        # A refactor cut short may be half done, so none of it is kept.
        entry["report"] = "The refactor ended at its step or time limit."
        _revert(work.repository, work.log, entry, criteria)
        return False
    if not work.repository.has_changes():
        entry["outcome"] = "nothing"
        logger.debug("refactor: nothing to change")
        work.log.save()
        return False
    tests, unmet = test_and_review(work, entry, criteria, None)
    if tests["exit_code"] != 0 or unmet:
        _revert(work.repository, work.log, entry, criteria)
        return False
    message = commit_message(work, "refactor", entry["report"])
    work.check_cancelled()
    work.repository.commit(message)
    entry["outcome"] = "applied"
    logger.debug("refactor: applied and committed")
    work.log.save()
    return True

"""Rebase of the issue's branch onto the base branch, resolving its conflicts."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from wonka import prompts
from wonka.agent import StepLimitError
from wonka.environment import install_dependencies
from wonka.git import Conflict
from wonka.implement.work import Work
from wonka.settings import command_timeout, max_rounds
from wonka.workspace import RebaseStep

MAX_PATCH_CHARS = 30_000
logger = logging.getLogger(__name__)


def _request(
    work: Work, conflict: Conflict, attempt: int, remaining: Sequence[str]
) -> str:
    """Describe one commit's conflicts, and those an earlier attempt left."""
    repository = work.repository
    base = repository.base_branch()
    pieces = [
        f"Rebasing the branch onto {base}, the base branch, stopped on a commit "
        f"whose changes conflict with {base}. Resolve the conflicts in the "
        "files below.",
        "Conflicted files:\n" + prompts.file_list(conflict.files),
    ]
    if attempt > 1:
        pieces.append(
            "An earlier attempt left conflict markers in these files:\n"
            + prompts.file_list(remaining)
        )
    pieces += [
        "The commit being replayed:\n"
        + prompts.fence(
            "diff", repository.commit_patch(conflict.commit)[:MAX_PATCH_CHARS]
        ),
        f"What {base} changed in those files:\n"
        + prompts.fence(
            "diff", repository.base_changes(conflict.files)[:MAX_PATCH_CHARS]
        ),
        "Implementation plan the branch carries out:\n"
        + prompts.fence("plan", work.plan),
        work.guidelines,
        work.lessons.section("implement", "review"),
    ]
    return "\n\n".join(piece for piece in pieces if piece)


def _attempt(
    work: Work, conflict: Conflict, attempt: int, remaining: Sequence[str]
) -> RebaseStep:
    """Run the rebase agent once on a commit's conflicts and log the attempt."""
    step: RebaseStep = {
        "commit": conflict.commit,
        "subject": conflict.subject,
        "files": list(conflict.files),
        "attempt": attempt,
        "model": work.models["rebase"].label,
        "tool_calls": [],
        "usage": {},
        "report": "",
        "resolved": False,
    }
    work.log.data["runs"][-1].setdefault("rebase", []).append(step)
    work.log.save()
    try:
        step["report"] = work.run_agent(
            "rebase", "rebase", _request(work, conflict, attempt, remaining), step
        )
    except StepLimitError:
        # What the agent resolved is kept; the markers decide what is left.
        step["report"] = "The rebase agent ended at the step limit."
    return step


def resolve_conflicts(work: Work) -> str | None:
    """Rebase onto the base branch, resolving each commit's conflicts.

    The rebase agent gets up to `max_rounds()` attempts at each commit the
    rebase stops on. Returns None once every commit is replayed, or what still
    conflicts, with the rebase aborted and the branch as it was.
    """
    work.log.set(status="rebasing")
    repository = work.repository
    conflict = repository.start_rebase()
    while conflict is not None:
        remaining: Sequence[str] = conflict.files
        for attempt in range(1, max_rounds() + 1):
            step = _attempt(work, conflict, attempt, remaining)
            remaining = repository.conflict_markers(conflict.files)
            step["resolved"] = not remaining
            work.log.save()
            if not remaining:
                break
        else:
            repository.abort_rebase()
            logger.debug("rebase: gave up on %s", conflict.commit[:12])
            return (
                f"The conflicts of {conflict.subject!r} with "
                f"{repository.base_branch()} "
                f"are still unresolved in: {', '.join(remaining)}."
            )
        conflict = repository.continue_rebase()
    logger.debug("rebase: every conflict resolved")
    # The base branch may have brought new dependencies.
    install_dependencies(repository.path, command_timeout())
    return None

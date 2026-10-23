"""Rebase of the issue's branch onto the default branch, resolving its conflicts."""

from __future__ import annotations

import logging
from collections.abc import Sequence

from wonka import prompts
from wonka.agent import StepLimitError, run_agent
from wonka.environment import install_dependencies
from wonka.git import Conflict
from wonka.implement.work import Work
from wonka.models import ModelFactory
from wonka.settings import command_timeout, max_rounds
from wonka.tools import repository_tools
from wonka.workspace import RebaseStep

MAX_PATCH_CHARS = 30_000
logger = logging.getLogger(__name__)


def _request(
    work: Work, conflict: Conflict, attempt: int, remaining: Sequence[str]
) -> str:
    """Describe one commit's conflicts, and those an earlier attempt left."""
    repository = work.repository
    listing = "\n".join(f"- {name}" for name in conflict.files)
    pieces = [
        "Rebasing the branch onto the default branch stopped on a commit whose "
        "changes conflict with the default branch. Resolve the conflicts in the "
        "files below.",
        "Conflicted files:\n" + prompts.fence("changed_files", listing),
    ]
    if attempt > 1:
        left = "\n".join(f"- {name}" for name in remaining)
        pieces.append(
            "An earlier attempt left conflict markers in these files:\n"
            + prompts.fence("changed_files", left)
        )
    pieces += [
        "The commit being replayed:\n"
        + prompts.fence(
            "diff", repository.commit_patch(conflict.commit)[:MAX_PATCH_CHARS]
        ),
        "What the default branch changed in those files:\n"
        + prompts.fence(
            "diff", repository.default_changes(conflict.files)[:MAX_PATCH_CHARS]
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
    model = work.models["rebase"]
    step: RebaseStep = {
        "commit": conflict.commit,
        "subject": conflict.subject,
        "files": list(conflict.files),
        "attempt": attempt,
        "model": model.label,
        "tool_calls": [],
        "usage": {},
        "report": "",
        "resolved": False,
    }
    work.log.data["runs"][-1].setdefault("rebase", []).append(step)
    work.log.save()
    try:
        step["report"] = run_agent(
            name="rebase",
            model=ModelFactory.create(model),
            system_prompt=prompts.load("rebase.md"),
            tools=repository_tools(work.repository.path, command_timeout()),
            request=_request(work, conflict, attempt, remaining),
            max_steps=model.max_agent_steps,
            on_progress=lambda progress: work.record(step, progress),
        )
    except StepLimitError:
        # What the agent resolved is kept; the markers decide what is left.
        step["report"] = "The rebase agent ended at the step limit."
    return step


def resolve_conflicts(work: Work) -> str | None:
    """Rebase onto the default branch, resolving each commit's conflicts.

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
                f"The conflicts of {conflict.subject!r} with the default branch "
                f"are still unresolved in: {', '.join(remaining)}."
            )
        conflict = repository.continue_rebase()
    logger.debug("rebase: every conflict resolved")
    # The default branch may have brought new dependencies.
    install_dependencies(repository.path, command_timeout())
    return None

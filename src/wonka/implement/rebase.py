"""Update of the issue's branch with the base branch, resolving its conflicts.

The branch is rebased onto the base branch or merges it, as `[github]`
`branch_update` says; only the git operations and a few lines of the agent's
request differ.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence

from wonka import prompts
from wonka.agent import StepLimitError
from wonka.environment import install_dependencies
from wonka.git import Conflict, UpdateMethod
from wonka.implement.cancel import CancelledError
from wonka.implement.work import Work
from wonka.settings import branch_update, command_timeout, max_rounds
from wonka.workspace import RebaseStep

MAX_PATCH_CHARS = 30_000
logger = logging.getLogger(__name__)


def _sides(
    work: Work, method: UpdateMethod, conflict: Conflict
) -> tuple[str, str, str]:
    """Say what the update does, which marker side is which, and the branch's side.

    A rebase replays the branch's commits onto the base branch and a merge
    brings the base branch into the branch, so their markers are the other way
    round.
    """
    repository = work.repository
    base = repository.base_branch()
    if method == "rebase":
        return (
            f"Rebasing the branch onto {base}, the base branch, stopped on a "
            f"commit whose changes conflict with {base}. Resolve the conflicts "
            "in the files below.",
            f"In each conflict, the side after `<<<<<<<` is {base}, with the "
            "branch's earlier commits already replayed, and the side before "
            "`>>>>>>>` is the commit being replayed, the branch's change.",
            "The commit being replayed:\n"
            + prompts.fence(
                "diff", repository.commit_patch(conflict.commit)[:MAX_PATCH_CHARS]
            ),
        )
    return (
        f"Merging {base}, the base branch, into the branch stopped on changes "
        f"that conflict with the branch's. Resolve the conflicts in the files "
        "below.",
        "In each conflict, the side after `<<<<<<<` is the branch, and the side "
        f"before `>>>>>>>` is {base}.",
        "What the branch changed in those files:\n"
        + prompts.fence(
            "diff", repository.branch_changes(conflict.files)[:MAX_PATCH_CHARS]
        ),
    )


def _request(
    work: Work,
    method: UpdateMethod,
    conflict: Conflict,
    attempt: int,
    remaining: Sequence[str],
) -> str:
    """Describe one stop's conflicts, and those an earlier attempt left."""
    repository = work.repository
    base = repository.base_branch()
    summary, sides, branch_side = _sides(work, method, conflict)
    pieces = [
        summary,
        "Conflicted files:\n" + prompts.file_list(conflict.files),
        sides,
    ]
    if attempt > 1:
        pieces.append(
            "An earlier attempt left conflict markers in these files:\n"
            + prompts.file_list(remaining)
        )
    pieces += [
        branch_side,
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
    work: Work,
    method: UpdateMethod,
    conflict: Conflict,
    attempt: int,
    remaining: Sequence[str],
) -> RebaseStep:
    """Run the rebase agent once on a stop's conflicts and log the attempt."""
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
            "rebase",
            "rebase",
            _request(work, method, conflict, attempt, remaining),
            step,
        )
    except StepLimitError:
        # What the agent resolved is kept; the markers decide what is left.
        step["report"] = "The rebase agent ended at the step limit."
    return step


def resolve_conflicts(work: Work) -> str | None:
    """Update the branch with the base branch, resolving each stop's conflicts.

    The rebase agent gets up to `max_rounds()` attempts at each commit a
    rebase stops on, or at the merge. Returns None once the update is done, or
    what still conflicts, with the update aborted and the branch as it was.
    """
    work.log.set(status="rebasing")
    repository = work.repository
    method = branch_update()
    conflict = repository.start_update(method)
    while conflict is not None:
        remaining: Sequence[str] = conflict.files
        for attempt in range(1, max_rounds() + 1):
            try:
                work.check_cancelled()
                step = _attempt(work, method, conflict, attempt, remaining)
                work.check_cancelled()
            except CancelledError:
                repository.abort_update()
                raise
            remaining = repository.conflict_markers(conflict.files)
            step["resolved"] = not remaining
            work.log.save()
            if not remaining:
                break
        else:
            repository.abort_update()
            logger.debug("rebase: gave up on %s", conflict.commit[:12])
            return (
                f"The conflicts of {conflict.subject!r} with "
                f"{repository.base_branch()} "
                f"are still unresolved in: {', '.join(remaining)}."
            )
        conflict = repository.continue_update()
    logger.debug("rebase: every conflict resolved")
    # The base branch may have brought new dependencies.
    install_dependencies(repository.path, command_timeout())
    return None

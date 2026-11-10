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
from wonka.apply.cancel import CancelledError
from wonka.apply.review import update_section
from wonka.apply.work import Work
from wonka.environment import install_dependencies
from wonka.git import Conflict, UpdateMethod
from wonka.settings import branch_update, command_timeout, max_rounds
from wonka.tools import writing_tools, written_paths
from wonka.workspace import Criterion, RebaseStep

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
            "The commit being replayed, with only its changes to those files:\n"
            + prompts.fence(
                "diff",
                repository.commit_patch(conflict.commit, conflict.files)[
                    :MAX_PATCH_CHARS
                ],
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


def _deleted(work: Work, conflict: Conflict) -> list[str]:
    """Say which files Wonka removed because one side deleted them."""
    base = work.repository.base_branch()
    sections = []
    if conflict.deleted_by_branch:
        sections.append(
            f"The branch deleted these files and {base} changed them, so Wonka "
            f"removed them. Carry {base}'s changes over to where the branch moved "
            "that content, if it did:\n" + prompts.file_list(conflict.deleted_by_branch)
        )
    if conflict.deleted_by_base:
        sections.append(
            f"{base} deleted these files and the branch changed them, so Wonka "
            f"removed them. Carry the branch's changes over to where {base} moved "
            "that code, if the plan needs them:\n"
            + prompts.file_list(conflict.deleted_by_base)
        )
    return sections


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
        *_deleted(work, conflict),
        "Each conflict, with the lines around it:\n"
        + prompts.fence(
            "conflicts", repository.conflict_hunks(conflict.files)[:MAX_PATCH_CHARS]
        ),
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
    return prompts.join(pieces)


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
            writing_tools(work.repository.path),
        )
    except StepLimitError:
        # What the agent resolved is kept; the markers decide what is left.
        step["report"] = "The rebase agent ended at its step or time limit."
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
    work.log.data["runs"][-1]["updated_from"] = repository.head_commit()
    conflict = repository.start_update(method)
    while conflict is not None:
        repository.remove_deleted(conflict)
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
    install_dependencies(repository.path, work.toolchain, command_timeout())
    return None


def reviewed_update(work: Work) -> tuple[list[Criterion], str] | None:
    """Return the earlier verdicts and what the update changed, for a narrow review.

    Work that passed review needs only the update checked, unless the verdicts
    were not all met or the rebase agent changed files that did not conflict.
    Returns None when the update needs the full review.
    """
    criteria = work.log.data.get("criteria", [])
    run = work.log.data["runs"][-1]
    steps = run.get("rebase", [])
    if not (steps and criteria and all(verdict["met"] for verdict in criteria)):
        return None
    files = sorted({name for step in steps for name in step["files"]})
    calls = [call for step in steps for call in step["tool_calls"]]
    if written_paths(calls) - set(files):
        return None
    before = run.get("updated_from") if branch_update() == "rebase" else None
    return criteria, update_section(work.repository, files, before)

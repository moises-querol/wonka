"""Bring work that stopped unfinished up to date with its base branch.

Unfinished work waits on its draft for a person, but a conflict with the base
branch needs none. The conflicts are resolved and the tests run, and nothing
else: no round, no review, and no change to the draft, its unmet criteria, or
who the work waits for. A branch whose tests fail after the update is left as
it was. No outcome of such a run decides how the work stands, as
`deciding_runs` says, so the work stays as stuck as it was.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Mapping, Sequence

from wonka.apply import dependencies
from wonka.apply.cancel import CancelledError
from wonka.apply.comments import CommentCheck
from wonka.apply.publish import commit_work
from wonka.apply.rebase import resolve_conflicts
from wonka.apply.rounds import run_tests
from wonka.apply.work import DailyBudgetError, Work, failed_outcome
from wonka.git import Issue, PullRequest, Repository, Terms
from wonka.providers import ModelSettings
from wonka.redact import log_tail
from wonka.toolchain import Toolchain
from wonka.workspace.audit import deciding_runs, stopped_by_outages
from wonka.workspace.budget import daily_reset
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import INTERRUPTED, NOT_UPDATED, UPDATED

logger = logging.getLogger(__name__)


def stalled(log: IssueLog) -> bool:
    """Whether the last run that decided how the work stands left it unfinished."""
    runs = deciding_runs(log.data["runs"])
    return bool(runs) and runs[-1]["outcome"] == "stalled"


def update_due(repository: Repository, log: IssueLog) -> bool:
    """Whether to resolve the conflicts of work that waits for a person.

    The same branch and base commits are tried once, whether the update or a
    person's comment started it, or every call would spend tokens on conflicts
    it cannot resolve. Outages in a row stop it as they stop any other work.
    """
    runs = log.data["runs"]
    if stopped_by_outages(runs):
        return False
    head, base = repository.head_commit(), repository.base_commit()
    if any(
        run["outcome"] in (NOT_UPDATED, "stalled")
        and run.get("updated_from") == head
        and run.get("updated_onto") == base
        for run in runs
    ):
        print(
            f"The branch's conflicts with {repository.base_branch()} could not be "
            "resolved; Wonka tries again once either branch moves."
        )
        return False
    return True


def update_stuck(
    *,
    workspace: IssueWorkspace,
    repository: Repository,
    log: IssueLog,
    plan: str,
    toolchains: Sequence[Toolchain],
    issue: Issue | None,
    models: Mapping[str, ModelSettings],
    cancelled: Callable[[], bool],
    pull_request: PullRequest | None,
    comments: CommentCheck,
    terms: Terms,
) -> int:
    """Resolve the branch's conflicts, run the tests, and push when they pass.

    Returns 1 when the branch was left as it was. A spent daily budget starts
    no run, so a later call tries again.
    """
    work = Work(
        repository=repository,
        workspace=workspace,
        log=log,
        plan=plan,
        comments=(),
        checks=(),
        models=models,
        cancelled=cancelled,
        terms=terms,
        installed={toolchain.folder for toolchain in toolchains},
    )
    try:
        work.check_budget()
    except DailyBudgetError:
        print(
            "The repository reached its daily token budget, so the conflicts are "
            f"resolved at {daily_reset()}, when the UTC day ends."
        )
        return 0
    if not dependencies.settle(workspace, repository, log, plan, toolchains, issue):
        return 0
    # What a failed run left uncommitted passed no test, and is not pushed.
    repository.discard_changes()
    with log.step("install"):
        dependencies.install(repository, toolchains, log)
    if dependencies.write(workspace, repository, log):
        with log.step("install"):
            dependencies.install(repository, toolchains, log)
    before = repository.head_commit()
    run = log.begin_run("conflicts")
    run["model_calls"] = comments.model_calls
    run["updated_from"] = before
    run["updated_onto"] = repository.base_commit()
    try:
        work.check_cancelled()
        failure = resolve_conflicts(work)
        if failure is None:
            log.set(status="testing")
            tests = run_tests(work, run)
            if tests["exit_code"] != 0:
                failure = (
                    "The tests fail once the conflicts with "
                    f"{repository.base_branch()} are resolved:\n"
                    f"{tests['output_tail']}"
                )
        if failure is None:
            commit_work(work, pull_request, "conflicts")
            log.set(status="publishing")
            work.check_cancelled()
            repository.push()
    except CancelledError:
        log.finish_run("cancelled", status="pr_open")
        print("Cancelled by `/wonka cancel`: nothing was pushed.")
        return 0
    except KeyboardInterrupt:
        log.finish_run(INTERRUPTED, status="pr_open")
        raise
    except BaseException as error:
        run["error"] = log_tail(str(error) or type(error).__name__)
        outcome = failed_outcome(error)
        log.finish_run(NOT_UPDATED if outcome == "error" else outcome, status="pr_open")
        raise
    if failure is not None:
        repository.discard_changes(before)
        run["failure"] = log_tail(failure)
        log.finish_run(NOT_UPDATED, status="pr_open")
        print(
            "The unfinished work could not be brought up to date with the base "
            f"branch, so its branch stays as it was.\n{failure}",
            file=sys.stderr,
        )
        return 1
    log.finish_run(UPDATED, status="pr_open", head_commit=repository.head_commit())
    if pull_request is not None:
        print(pull_request.url)
    print(
        "Brought the unfinished work up to date with the base branch; its "
        "tests pass, and its pull request stays a draft."
    )
    return 0

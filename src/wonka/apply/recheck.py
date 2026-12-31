"""Judge again the head a person pushed to work that stopped unfinished.

Unfinished work waits on its draft for a person. When a trusted person pushes
to its branch, the new head gets the tests and review that end a round, and
nothing else: no agent changes a file and nothing is committed or pushed. The
pull request's notice then says what that commit still fails, or that the work
is done, and done work leaves draft as the draft setting says. Each head is
judged once, since the run records it as the commit it judged.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Mapping, Sequence

from wonka.apply import dependencies
from wonka.apply.ci_review import CiReview
from wonka.apply.comments import CommentCheck
from wonka.apply.idle import report_idle
from wonka.apply.notice import finished_notice, unfinished_notice, write_notice
from wonka.apply.rounds import test_and_review, unfinished_failure
from wonka.apply.work import DailyBudgetError, Work, failed_outcome
from wonka.git import (
    Forge,
    Issue,
    NotFoundError,
    PullRequest,
    Repository,
    Trust,
)
from wonka.git.pushes import NO_ROLE
from wonka.providers import ModelSettings
from wonka.redact import log_tail
from wonka.toolchain import Toolchain
from wonka.workspace.audit import deciding_runs
from wonka.workspace.budget import daily_reset
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import INTERRUPTED, PullRequestDetails

# The trigger of the run, and the input of its one round, that judge a push.
RECHECK = "recheck"
logger = logging.getLogger(__name__)


def _unfinished(log: IssueLog) -> bool:
    """Whether the latest run that ended the work's rounds left it unfinished."""
    ended = [
        run
        for run in deciding_runs(log.data["runs"])
        if run["outcome"] in ("published", "stalled")
    ]
    return bool(ended) and ended[-1]["outcome"] == "stalled"


def to_recheck(
    github: Forge,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    trusted: Trust,
) -> PullRequest | None:
    """The draft of unfinished work whose head a trusted person pushed and no
    run judged yet; None for any other.

    The run that judged a commit, or Wonka's own run that pushed it, records
    it, so Wonka's pushes are never judged again. Who pushed is read from
    GitHub: a bot's push, or an untrusted account's, is not judged.
    """
    if pull_request is None or not pull_request.draft or not _unfinished(log):
        return None
    head = pull_request.head_commit
    if not head or head == log.data.get("head_commit"):
        return None
    try:
        pusher = github.pusher(slug, pull_request.branch, head)
    except NotFoundError as error:
        print(f"Not judging commit {head}: who pushed it cannot be read: {error}")
        return None
    if pusher is None:
        print(f"Not judging commit {head}: GitHub records no push of it.")
        return None
    if pusher.bot:
        print(f"Not judging commit {head}: {pusher.login} pushed it, not a person.")
        return None
    login = pusher.login
    if not trusted.trusts_account(login, NO_ROLE) and not trusted.trusts_account(
        login, github.association(slug, login)
    ):
        print(f"Not judging commit {head}: {login} pushed it, who is not trusted.")
        return None
    logger.info("%s pushed commit %s to the unfinished work", login, head)
    return pull_request


def recheck(
    *,
    github: Forge,
    workspace: IssueWorkspace,
    repository: Repository,
    log: IssueLog,
    plan: str,
    toolchains: Sequence[Toolchain],
    issue: Issue | None,
    models: Mapping[str, ModelSettings],
    cancelled: Callable[[], bool],
    pull_request: PullRequest,
    comments: CommentCheck,
    ci: CiReview,
) -> int:
    """Run the tests and review on the clone's head, the pull request's, and
    say in its notice what they found.

    Returns 1 when the work is still unfinished. Work that is done is then
    handled as a call with nothing to do handles it, which marks a green
    draft ready. A cancel or a spent daily budget leaves the head unjudged,
    so a later call judges it.
    """
    slug = log.code_slug
    if not dependencies.settle(workspace, repository, log, plan, toolchains, issue):
        return 0
    with log.step("install"):
        dependencies.install(repository, toolchains, log)
    work = Work(
        repository=repository,
        workspace=workspace,
        log=log,
        plan=plan,
        comments=(),
        checks=(),
        models=models,
        cancelled=cancelled,
        terms=github.terms,
        installed={toolchain.folder for toolchain in toolchains},
    )
    head = repository.head_commit()
    if cancelled():
        print(f"Cancelled by `/wonka cancel` before commit {head} was judged.")
        return 0
    try:
        work.check_budget()
    except DailyBudgetError:
        print(
            "The repository reached its daily token budget, so commit "
            f"{head} is judged at {daily_reset()}, when the UTC day ends."
        )
        return 0
    run = log.begin_run(RECHECK)
    try:
        entry = log.begin_round(RECHECK, by_agent=False)
        tests, unmet = test_and_review(work, entry, None, None)
    except KeyboardInterrupt:
        log.finish_run(INTERRUPTED, status="pr_open")
        raise
    except BaseException as error:
        run["error"] = log_tail(str(error) or type(error).__name__)
        log.finish_run(failed_outcome(error), status="pr_open")
        raise
    failure = unfinished_failure(tests, unmet, log.data.get("criteria_conflicts", []))
    recorded: PullRequestDetails = {
        "number": pull_request.number,
        "url": pull_request.url,
    }
    if failure is None:
        write_notice(github, slug, pull_request.number, finished_notice(head))
        log.finish_run(
            "published", status="pr_open", head_commit=head, pull_request=recorded
        )
        print(f"The tests pass and every acceptance criterion is met at {head}.")
        report_idle(github, repository, slug, pull_request, log, comments, ci, plan)
        return 0
    run["failure"] = log_tail(failure)
    write_notice(github, slug, pull_request.number, unfinished_notice(failure, head))
    log.finish_run("stalled", status="pr_open", head_commit=head, pull_request=recorded)
    print(
        f"Judged commit {head}: the work is still unfinished, so its pull "
        f"request stays a draft.\n{failure}",
        file=sys.stderr,
    )
    return 1

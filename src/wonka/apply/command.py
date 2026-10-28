"""Implement a plan on the issue's branch and open its pull request."""

from __future__ import annotations

import argparse
import hashlib
import logging
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from wonka.apply.bots import count_run, ignoring_bots, report_ignored
from wonka.apply.cancel import CancelledError, cancel_check
from wonka.apply.ci_review import CiReview, mark_reviewed, review_ci
from wonka.apply.comments import CommentCheck, check_comments, mark_checked
from wonka.apply.draft import hold, release
from wonka.apply.learn import learn, learn_merged
from wonka.apply.publish import commit_work, publish
from wonka.apply.rebase import resolve_conflicts
from wonka.apply.refactor import discard_unfinished, refactor
from wonka.apply.rounds import Unfinished, run_rounds, run_tests
from wonka.apply.work import Work
from wonka.environment import check_baseline, install_dependencies
from wonka.git import (
    Account,
    Check,
    Comment,
    GitHub,
    IssueReference,
    PullRequest,
    Repository,
)
from wonka.plan.command import refusal
from wonka.settings import (
    base_branch,
    branch_update,
    command_timeout,
    github_account,
    github_host,
    max_bot_runs,
    model_settings,
    prefix,
    trust,
)
from wonka.workspace import (
    UPDATED,
    IssueLog,
    IssueWorkspace,
    StepTimes,
    deciding_runs,
    record_times,
)

_MAX_BRANCH_SLUG_CHARS = 50
logger = logging.getLogger(__name__)


def branch_name(number: int, title: str) -> str:
    """Name the issue's branch after Wonka's prefix, its number, and its title."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    slug = slug[:_MAX_BRANCH_SLUG_CHARS].strip("-")
    return f"{prefix()}{number}-{slug or 'issue'}"


def _check_baseline(
    workspace: IssueWorkspace, repository: Repository
) -> StepTimes | None:
    """Run the tests before any change, unless they passed on the same files.

    The clone does not differ from the base branch here, so the outcome
    depends only on that branch's files, its lock file among them; a pass is
    remembered by their tree for every issue of the repository. Returns the
    run's times, or None when it was skipped.
    """
    tree = repository.base_tree()
    record = workspace.baseline
    if record.is_file() and record.read_text(encoding="utf-8").strip() == tree:
        logger.debug("baseline: passed before on tree %s; not run again", tree[:12])
        return None
    logger.info("baseline: running the tests before any change")
    times: StepTimes = {}
    # No run exists yet to save the times into; the next one keeps them.
    with record_times(times, lambda: None):
        check_baseline(repository.path, command_timeout())
    record.write_text(f"{tree}\n", encoding="utf-8")
    return times


def plan_hash(plan: str) -> str:
    """Fingerprint a plan, so a later call can tell that it was edited."""
    return hashlib.sha256(plan.encode("utf-8")).hexdigest()


def _prepare_branch(repository: Repository, log: IssueLog) -> bool:
    """Switch to the issue's up-to-date branch and update it with the base one.

    The update rebases or merges, as `[github]` `branch_update` says. Returns
    whether it applied; one that conflicts is left for the run to resolve. A
    branch that already exists for the issue under Wonka's prefix is reused,
    even when the issue was renamed since. Branches outside the prefix belong
    to someone else and are never touched.
    """
    issue = log.data["issue"]
    repository.fetch()
    repository.require_base()
    branch = (
        log.data.get("branch")
        or repository.find_branch(f"{prefix()}{issue['number']}-")
        or branch_name(issue["number"], issue["title"])
    )
    logger.debug("branch: %s", branch)
    repository.switch_to_branch(branch, log.data.get("head_commit"))
    log.set(branch=branch)
    return repository.update_onto_base(branch_update())


def _prepare_repository(
    workspace: IssueWorkspace,
    reference: IssueReference,
    log: IssueLog,
    account: Account,
) -> tuple[Repository, bool]:
    """Return the issue's clone on its branch, with dependencies installed.

    Also returns whether the branch conflicts with the base branch.
    """
    repository = Repository.open_or_clone(
        reference.clone_url,
        workspace.repository,
        command_timeout(),
        account.identity(reference.slug),
        lambda: account.environment(reference.slug),
        base_branch(),
    )
    discard_unfinished(repository, log)
    conflicted = not _prepare_branch(repository, log)
    install_dependencies(repository.path, command_timeout())
    return repository, conflicted


def _trigger(
    log: IssueLog,
    plan_sha256: str,
    comments: Sequence[Comment],
    checks: Sequence[Check],
    has_changes: bool,
    conflicted: bool,
) -> str | None:
    """Decide why this call has work to do, or return None when it has none."""
    if not log.data.get("runs"):
        return "plan"
    if log.data.get("plan_sha256") != plan_sha256:
        return "plan_updated"
    if log.data.get("status") != "pr_open" or has_changes:
        return "resume"
    if comments:
        return "pr_comments"
    if checks:
        return "ci_failures"
    return "conflicts" if conflicted else None


def _update_only(work: Work, trigger: str) -> bool:
    """Whether the resolved update of unfinished work is all this run does.

    When the last run stalled, the rounds would only fail on the criteria it
    left unmet, so a branch whose tests pass after the update is just pushed.
    """
    if trigger != "conflicts":
        return False
    earlier = deciding_runs(work.log.data["runs"][:-1])
    if not earlier or earlier[-1]["outcome"] != "stalled":
        return False
    work.log.set(status="testing")
    return run_tests(work, work.log.data["runs"][-1])["exit_code"] == 0


def _report_idle(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    comments: CommentCheck,
    ci: CiReview,
) -> None:
    """Say why a call has nothing to do, marking a green draft ready first."""
    # A pull request that is no longer open is still the one in the log.
    recorded = log.data.get("pull_request", {}).get("url", "none")
    url = pull_request.url if pull_request else recorded
    if comments.skipped:
        count = len(comments.skipped)
        print(f"Checked {count} new comment(s); none asks for a change.")
    if ci.pending:
        print(f"{len(ci.pending)} CI check(s) are still running.")
    if release(github, repository, slug, pull_request, log, ci.passed):
        print("Every check passed; marked the pull request ready for review.")
    print(f"Nothing to do. Pull request: {url}")


def _check_recorded_pull_request(
    workspace: IssueWorkspace, reference: IssueReference, log: IssueLog
) -> tuple[bool, GitHub | None]:
    """Check a recorded pull request before touching the clone.

    Return whether the issue is finished and the client used for the lookup,
    so the normal workflow can reuse it. Unfinished work that was merged is
    learned from first.
    """
    recorded = log.data.get("pull_request")
    if not recorded:
        return False, None
    url = recorded["url"]
    if log.data.get("status") == "merged":
        learn_merged(workspace, log)
        print(f"Pull request merged: {url}. Nothing more to do.")
        return True, None
    github = GitHub(github_account())
    state = github.pull_request_state(reference.slug, recorded["number"])
    if state == "merged":
        log.set(status="merged")
        learn_merged(workspace, log)
        print(f"Pull request merged: {url}. Nothing more to do.")
        return True, None
    if state == "closed":
        log.set(status="closed")
        print(
            f"Pull request closed without merging: {url}. Reopen it on "
            "GitHub to continue the work, or delete the issue's folder "
            "and branch to start over."
        )
        return True, None
    if log.data.get("status") == "closed":
        log.set(status="pr_open")
    return False, github


def _apply(workspace: IssueWorkspace, log: IssueLog, plan: str) -> int:
    reference = IssueReference.parse(log.data["issue"]["url"], github_host())
    finished, github = _check_recorded_pull_request(workspace, reference, log)
    if finished:
        return 0
    repository, conflicted = _prepare_repository(
        workspace, reference, log, github_account()
    )
    if github is None:
        github = GitHub(github_account())
    models = model_settings()
    pull_request = github.find_pull_request(reference.slug, repository.current_branch())
    cancelled = cancel_check(github, reference, pull_request, log, trust())
    comments = check_comments(
        github=github,
        model=models["triage"],
        slug=reference.slug,
        pull_request=pull_request,
        log=log,
        trust=trust(),
        bots=not ignoring_bots(log),
    )
    report_ignored(log)
    ci = review_ci(
        github=github, slug=reference.slug, pull_request=pull_request, log=log
    )
    if ci.unreadable:
        print(
            f"Could not read the pull request's CI checks: {ci.unreadable}. "
            "Failed checks are not fixed and the pull request is not marked "
            "ready until the token may read checks and Actions.",
            file=sys.stderr,
        )
    logger.debug(
        "pull request: %s", pull_request.url if pull_request else "none open yet"
    )
    plan_sha256 = plan_hash(plan)
    trigger = _trigger(
        log,
        plan_sha256,
        comments.actionable,
        ci.failed,
        repository.has_changes(),
        conflicted,
    )
    if trigger is None:
        _report_idle(
            github, repository, reference.slug, pull_request, log, comments, ci
        )
        return 0
    baseline = None
    if not repository.changed_files():
        baseline = _check_baseline(workspace, repository)

    run = log.begin_run(trigger, baseline)
    count_run(log, trigger, comments.actionable, max_bot_runs())
    run["model_calls"] = comments.model_calls
    if ci.failed:
        run["ci_failures"] = [check.name for check in ci.failed]
    log.set(plan_sha256=plan_sha256)
    work = Work(
        repository=repository,
        workspace=workspace,
        log=log,
        plan=plan,
        comments=comments.actionable,
        checks=ci.failed,
        models=models,
        cancelled=cancelled,
    )
    try:
        work.check_cancelled()
        hold(github, reference.slug, pull_request, log)
        conflict = resolve_conflicts(work) if conflicted else None
        updated = not conflict and _update_only(work, trigger)
        if conflict:
            unfinished: Unfinished | None = Unfinished(conflict)
        elif updated:
            unfinished = None
        else:
            unfinished = run_rounds(work, trigger)
        work.check_cancelled()
        # Stalled work is published as a draft for a person to finish, unless
        # there is nothing to show.
        if unfinished:
            run["failure"] = unfinished.failure
        if unfinished and not (
            unfinished.stalled and (pull_request or repository.changed_files())
        ):
            log.finish_run("failed", status="failed")
            print(unfinished.failure, file=sys.stderr)
            return 1
        target = commit_work(work, pull_request, trigger)
        # A run that addresses review comments, CI failures, or conflicts must
        # change nothing else, and unfinished work is not cleaned up.
        refactored = not (
            unfinished or comments.actionable or ci.failed or trigger == "conflicts"
        ) and refactor(work)
        log.set(status="publishing")
        pull_request = publish(
            work,
            github,
            target,
            refactored,
            unfinished.failure if unfinished else None,
        )
    except CancelledError:
        log.finish_run("cancelled", status="pr_open" if pull_request else "planned")
        print(
            "Cancelled by `/wonka cancel`: nothing more was committed or pushed, "
            "and the work so far stays in the clone."
        )
        return 0
    except BaseException as error:
        run["error"] = str(error) or type(error).__name__
        log.finish_run("error", status="failed")
        raise
    mark_checked(log, comments.actionable, "addressed")
    if ci.failed:
        mark_reviewed(log, pull_request)
    log.finish_run(
        UPDATED if updated else "stalled" if unfinished else "published",
        status="pr_open",
        head_commit=repository.head_commit(),
        pull_request={"number": pull_request.number, "url": pull_request.url},
    )
    print(pull_request.url)
    if updated:
        print(
            "Brought the unfinished work up to date with the base branch; its "
            "tests pass, and its pull request stays a draft."
        )
        return 0
    if unfinished:
        print(
            "A round changed no file, so the work stopped unfinished and its "
            f"pull request stays a draft.\n{unfinished.failure}",
            file=sys.stderr,
        )
        return 1
    # The run is recorded as published first, so an error here loses only
    # its lessons.
    learn(work)
    return 0


def apply_plan(plan_path: Path) -> int:
    """Carry the issue of a plan as far as it can go in one call."""
    with IssueWorkspace(plan_path.resolve().parent).lock():
        return apply_held(plan_path)


def apply_held(plan_path: Path) -> int:
    """Implement as `apply_plan` does, for a caller that holds the lock."""
    plan_path = plan_path.resolve()
    plan = plan_path.read_text(encoding="utf-8")
    reason = refusal(plan)
    if reason is not None:
        raise ValueError(
            f"The plan refuses its issue: {reason} Replace {plan_path} with a "
            "plan to implement it."
        )
    workspace = IssueWorkspace(plan_path.parent)
    return _apply(workspace, IssueLog.load(workspace), plan)


def run(args: argparse.Namespace) -> int:
    return apply_plan(Path(args.plan))

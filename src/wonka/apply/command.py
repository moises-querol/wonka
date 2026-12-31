"""Implement a plan on the issue's branch and open its pull request."""

from __future__ import annotations

import argparse
import hashlib
import logging
import re
import sys
from collections.abc import Sequence
from dataclasses import replace

from wonka.apply import dependencies
from wonka.apply.amend import amend_plan
from wonka.apply.bots import count_run, ignoring_bots, report_ignored
from wonka.apply.cancel import CancelledError, cancel_check
from wonka.apply.ci_review import CiReview, mark_reviewed, record_checks, review_ci
from wonka.apply.comments import CommentCheck, check_comments, mark_checked
from wonka.apply.draft import hold
from wonka.apply.ending import record_ending
from wonka.apply.idle import report_idle
from wonka.apply.issues import open_requested
from wonka.apply.learn import learn
from wonka.apply.merge_queue import pending_fix, take_fix, waits_in_queue
from wonka.apply.publish import commit_work, publish
from wonka.apply.rebase import resolve_conflicts
from wonka.apply.recheck import recheck, to_recheck
from wonka.apply.refactor import discard_unfinished, refactor
from wonka.apply.rounds import Unfinished, run_rounds
from wonka.apply.stuck import stalled, update_due, update_stuck
from wonka.apply.work import DailyBudgetError, Work, failed_outcome
from wonka.clean.retention import finish
from wonka.dependencies.record import waits
from wonka.environment import check_baseline, recording
from wonka.git import (
    Account,
    Check,
    Comment,
    Forge,
    Issue,
    IssueReference,
    PullRequest,
    Repository,
    RepositoryReference,
    Trust,
)
from wonka.issue_base import check_kept_base
from wonka.model_errors import explained
from wonka.output import print_warning
from wonka.plan.sections import (
    SPLIT,
    already_done,
    person_only,
    refusal,
    split,
)
from wonka.profiles import planned_profile
from wonka.providers import ModelSettings
from wonka.redact import log_tail
from wonka.repository_settings import Loaded, configure, record, report
from wonka.serve.base import marker_label
from wonka.settings import (
    base_branch,
    branch_update,
    code_host,
    command_timeout,
    forge,
    issue_workspace,
    max_bot_runs,
    model_settings,
    prefix,
    repository_scope,
    status_label_prefix,
    trust,
    workspace_store,
)
from wonka.targets import branch_naming
from wonka.toolchain import Toolchain
from wonka.toolchain import resolve as resolve_toolchain
from wonka.workspace.audit import deciding_runs
from wonka.workspace.budget import daily_reset
from wonka.workspace.issue import IssueLog, IssueWorkspace, record_times
from wonka.workspace.log import (
    BUDGET,
    INTERRUPTED,
    StepTimes,
    has_open_pull_request,
)
from wonka.workspace.usage import record_usage

_MAX_BRANCH_SLUG_CHARS = 50
_DAILY_BUDGET_STOPPED = (
    "The repository reached its daily token budget, so the run stopped at a "
    "round boundary."
)
logger = logging.getLogger(__name__)


def branch_name(stem: str, title: str) -> str:
    """Name the issue's branch after its `branch_naming` stem and title."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    slug = slug[:_MAX_BRANCH_SLUG_CHARS].strip("-")
    return f"{stem}{slug or 'issue'}"


def _check_baseline(
    workspace: IssueWorkspace,
    repository: Repository,
    toolchains: Sequence[Toolchain],
    log: IssueLog,
) -> StepTimes | None:
    """Run the checks before any change, unless they passed on the same files.

    The clone does not differ from the base branch here, so the outcome
    depends only on that branch's files, its lock file among them; a pass is
    remembered by their tree for every issue that changes the repository.
    Returns the run's times, or None when it was skipped.
    """
    tree = repository.base_tree()
    if workspace.store.baseline(log.code_slug) == tree:
        logger.debug(
            "Skipped the tests before any change because they passed on tree %s",
            tree[:12],
        )
        return None
    logger.info("Started running the tests before any change")
    times: StepTimes = {}
    # No run exists yet to save the times into; the next one keeps them.
    # What the checks write, such as a type check's .tsbuildinfo, is not the
    # work's: the clone is left as it was.
    before = repository.dirty_files()
    with log.step("baseline"), record_times(times, lambda: None):
        try:
            check_baseline(repository.path, toolchains, command_timeout())
        finally:
            repository.check_protected(committed=False)
            repository.restore(repository.dirty_files() - before)
    workspace.store.save_baseline(log.code_slug, tree)
    return times


def plan_hash(plan: str) -> str:
    """Fingerprint a plan, so a later call can tell that it was edited."""
    return hashlib.sha256(plan.encode("utf-8")).hexdigest()


def _skips_baseline(
    github: Forge, reference: IssueReference, issue: Issue | None
) -> bool:
    """Whether the issue's marker says the base branch's own checks fail.

    `issue` is the issue as this call already read it; None reads it now.
    """
    if issue is None:
        issue = github.issue_details(reference)
    return marker_label(status_label_prefix()) in issue.labels


def _prepare_branch(
    repository: Repository, reference: IssueReference, log: IssueLog
) -> bool:
    """Switch to the issue's branch at its remote, and say whether it conflicts.

    The conflict is found without changing the branch, so a call with nothing
    to do leaves it where its remote is; a run updates it with the base. A
    branch that already exists for the issue under Wonka's prefix is reused,
    even when the issue was renamed since, unless `/wonka plan` asked for a
    fresh start: then what the clone holds is dropped, and the work starts on
    a branch no earlier work used unless the log names one. Branches outside
    the prefix belong to someone else and are never touched.
    """
    stem, title = branch_naming(
        prefix(), reference, log.code_slug, log.data["issue"]["title"]
    )
    repository.fetch()
    repository.require_base()
    branch = log.data.get("branch")
    if log.data.get("fresh_branch"):
        repository.discard_changes()
        branch = branch or _unused_branch(repository, branch_name(stem, title))
    elif not branch:
        branch = repository.find_branch(stem) or branch_name(stem, title)
    logger.debug("branch: %s", branch)
    repository.switch_to_branch(branch)
    log.data.pop("fresh_branch", None)
    log.set(branch=branch)
    return repository.conflicts_with_base()


def _unused_branch(repository: Repository, name: str) -> str:
    """Return `name`, or `name-2`, `name-3`, and so on, whichever is not a branch."""
    candidate, number = name, 2
    while repository.branch_exists(candidate):
        candidate, number = f"{name}-{number}", number + 1
    return candidate


def _prepare_repository(
    workspace: IssueWorkspace,
    reference: IssueReference,
    log: IssueLog,
    account: Account,
) -> tuple[Repository, tuple[Toolchain, ...], bool, Loaded]:
    """Return the issue's clone on its branch.

    The clone is of the repository the issue changes, and the `.wonka.yaml`
    of its fetched default branch applies to the rest of the call. Also
    returns the toolchains its files name, resolved before any model call,
    whether the branch conflicts with the base branch, and what was read of
    the repository's file. Their dependencies are installed only once a run
    starts, since most calls find nothing to do; the run resolves them again
    once it updates the branch.
    """
    slug = log.code_slug
    with log.step("clone"):
        repository = Repository.open_or_clone(
            RepositoryReference.from_slug(slug, account.host).clone_url,
            workspace.repository,
            command_timeout(),
            account.identity(slug),
            lambda: account.environment(slug),
            base_branch(),
        )
        repository.fetch()
        loaded = configure(repository, slug)
        # The base the plan was made on outranks the file and the config.
        if base := log.data.get("base"):
            repository.base = base
    with log.step("branch"):
        discard_unfinished(repository, log)
        conflicted = _prepare_branch(repository, reference, log)
    toolchains = resolve_toolchain(repository.path, slug)
    return repository, toolchains, conflicted, loaded


def _trigger(
    log: IssueLog,
    plan_sha256: str,
    comments: Sequence[Comment],
    checks: Sequence[Check],
    has_changes: bool,
    conflicted: bool,
) -> str | None:
    """Decide why this call has work to do, or return None when it has none.

    `/wonka apply` since the last run resumes the work even when its pull
    request is open with nothing new on it. A conflict or failed checks that
    took it out of the merge queue come before comments and checks, which
    the same run addresses too.
    """
    runs = log.data.get("runs")
    if not runs or not deciding_runs(runs):
        return "plan"
    if log.data.get("plan_sha256") != plan_sha256:
        return "plan_updated"
    if (
        log.data.get("status") != "pr_open"
        or has_changes
        or log.data.get("retry_after_run") == len(runs)
        or runs[-1]["outcome"] == BUDGET
    ):
        return "resume"
    if pending_fix(log):
        return "conflicts" if conflicted else "merge_queue"
    if comments:
        return "pr_comments"
    if checks:
        return "ci_failures"
    return "conflicts" if conflicted else None


def _finished(github: Forge, workspace: IssueWorkspace, log: IssueLog) -> bool:
    """Check a recorded pull request before touching the clone.

    Return whether the issue is finished, or its pull request waits in the
    merge queue, as `waits_in_queue` says. The ending is recorded as
    `record_ending` says; one it cannot record yet also stops the call, and
    a later one tries again.
    """
    recorded = log.data.get("pull_request")
    if not recorded:
        return False
    url = recorded["url"]
    ending = record_ending(github, workspace, log)
    if ending == "open":
        return waits_in_queue(github, log)
    if ending == "closed":
        print(
            f"Pull request closed without merging: {url}. Reopen it on "
            "GitHub to continue the work, or run `wonka clean --purge` and "
            "delete the branch to start over."
        )
    elif ending == "merged":
        print(f"Pull request merged: {url}. Nothing more to do.")
    return True


def _finish_run(
    work: Work,
    pull_request: PullRequest,
    ci: CiReview,
    unfinished: Unfinished | None,
) -> int:
    """Record a run that pushed its work, say how it ended, and learn from it."""
    log = work.log
    mark_checked(log, work.comments, "addressed")
    if ci.failed:
        mark_reviewed(log, pull_request)
    log.finish_run(
        "stalled" if unfinished else "published",
        status="pr_open",
        head_commit=work.repository.head_commit(),
        pull_request={"number": pull_request.number, "url": pull_request.url},
    )
    print(pull_request.url)
    if unfinished:
        print(
            "The work stopped unfinished, so its pull request stays a draft."
            f"\n{unfinished.failure}",
            file=sys.stderr,
        )
        return 1
    # The run is recorded as published first, so an error here loses only
    # its lessons.
    learn(work)
    return 0


def _amend_plan(
    github: Forge,
    workspace: IssueWorkspace,
    log: IssueLog,
    model: ModelSettings,
    slug: str,
    pull_request: PullRequest | None,
    plan: str,
    comments: CommentCheck,
    trusted: Trust,
    issue: Issue | None,
) -> tuple[str, CommentCheck]:
    """Save what people's comments and the issue's edit change in the plan;
    return it and the comments."""
    amended, calls = amend_plan(
        github=github,
        log=log,
        model=model,
        slug=slug,
        pull_request=pull_request,
        plan=plan,
        comments=comments.actionable,
        trust=trusted,
        issue=issue,
    )
    if amended != plan:
        workspace.store.save_plan(workspace.issue, amended)
        # Wonka's own change is no edit of a person's, so it does not reapply the plan.
        if log.data.get("plan_sha256") == plan_hash(plan):
            log.set(plan_sha256=plan_hash(amended))
    return amended, replace(comments, model_calls=[*comments.model_calls, *calls])


def _apply(workspace: IssueWorkspace, log: IssueLog, plan: str, waiting: bool) -> int:
    """Carry the issue as far as one call can, saving what it used as it ends."""
    try:
        return _apply_run(workspace, log, plan, waiting)
    finally:
        record_usage(workspace, log.data)


def _apply_run(
    workspace: IssueWorkspace, log: IssueLog, plan: str, waiting: bool
) -> int:
    reference = IssueReference.parse(log.data["issue"]["url"], code_host())
    github = forge()
    account = github.account
    # Most calls find nothing to do: checking is not progress on the issue.
    log.touch = False
    if _finished(github, workspace, log):
        return 0
    repository, toolchains, conflicted, loaded = _prepare_repository(
        workspace, reference, log, account
    )
    # Earlier runs' installs and tests ran code that could write the clone,
    # and an earlier version of Wonka could have committed what it wrote.
    repository.check_protected()
    models = model_settings()
    slug = log.code_slug
    pull_request = github.find_pull_request(slug, repository.current_branch())
    record(log.data, loaded, toolchains)
    target, number = (
        (slug, pull_request.number)
        if pull_request
        else (reference.slug, reference.number)
    )
    report(github, log.data, loaded, target, number)
    issue = check_kept_base(github, log.data, reference, repository.base_branch())
    log.save()
    # Before any model call, so that checking on a waiting issue costs none.
    if waits(log.data) and not dependencies.settle(
        workspace, repository, log, plan, toolchains, issue
    ):
        return 0
    trusted = trust()
    cancelled = cancel_check(github, reference, pull_request, log, trusted)
    comments = check_comments(
        github=github,
        model=models["triage"],
        slug=slug,
        pull_request=pull_request,
        log=log,
        trust=trusted,
        bots=not ignoring_bots(log),
    )
    report_ignored(log)
    ci = review_ci(
        github=github,
        slug=slug,
        pull_request=pull_request,
        log=log,
        base=repository.base_branch(),
    )
    if ci.unreadable:
        print_warning(
            f"Could not read the pull request's CI checks: {ci.unreadable}. "
            "Failed checks are not fixed and the pull request is not marked "
            "ready until the token may see checks and Actions."
        )
    logger.debug(
        "pull request: %s", pull_request.url if pull_request else "none open yet"
    )
    if waiting:
        # The work stopped unfinished and waits for a person: only their new
        # comments on its pull request resume it, not CI or bots.
        comments = replace(
            comments,
            actionable=[comment for comment in comments.actionable if not comment.bot],
        )
        ci = replace(ci, failed=[])
    plan, comments = _amend_plan(
        github,
        workspace,
        log,
        models["amend"],
        slug,
        pull_request,
        plan,
        comments,
        trusted,
        issue,
    )
    plan_sha256 = plan_hash(plan)
    if waiting:
        trigger = "pr_comments" if comments.actionable else None
    else:
        trigger = _trigger(
            log,
            plan_sha256,
            comments.actionable,
            ci.failed,
            repository.has_changes(),
            conflicted,
        )
    if trigger is None and waiting:
        judged = to_recheck(github, slug, pull_request, log, trusted)
        if judged is not None:
            log.touch = True
            return recheck(
                github=github,
                workspace=workspace,
                repository=repository,
                log=log,
                plan=plan,
                toolchains=toolchains,
                issue=issue,
                models=models,
                cancelled=cancelled,
                pull_request=judged,
                comments=comments,
                ci=ci,
            )
        if conflicted and update_due(repository, log):
            trigger = "conflicts"
    if trigger is None and waiting:
        url = log.data.get("pull_request", {}).get("url", "")
        print(
            "The work stopped unfinished; it goes on once a person comments on "
            f"{url} or pushes to its branch."
        )
        return 0
    if trigger is None:
        report_idle(
            github,
            repository,
            slug,
            pull_request,
            log,
            comments,
            ci,
            plan,
        )
        return 0
    log.touch = True
    if trigger == "conflicts" and (waiting or stalled(log)):
        return update_stuck(
            workspace=workspace,
            repository=repository,
            log=log,
            plan=plan,
            toolchains=toolchains,
            issue=issue,
            models=models,
            cancelled=cancelled,
            pull_request=pull_request,
            comments=comments,
            terms=github.terms,
        )
    # The run works on the branch updated with the base, as `branch_update`
    # says, and sets up the toolchains the updated files name. An update that
    # conflicts is aborted and left to `resolve_conflicts`.
    if not conflicted and not repository.update_onto_base(branch_update()):
        conflicted = True
    toolchains = resolve_toolchain(repository.path, slug)
    record(log.data, loaded, toolchains)
    if not dependencies.settle(workspace, repository, log, plan, toolchains, issue):
        return 0
    with log.step("install"):
        dependencies.install(repository, toolchains, log)
    baseline = None
    if not repository.changed_files() and not _skips_baseline(github, reference, issue):
        baseline = _check_baseline(workspace, repository, toolchains, log)
    # After the baseline, which tests the base branch's own files.
    if dependencies.write(workspace, repository, log):
        with log.step("install"):
            dependencies.install(repository, toolchains, log)

    run = log.begin_run(
        trigger,
        baseline,
        planned=planned_profile(plan, plan_sha256),
    )
    count_run(log, trigger, comments.actionable, max_bot_runs())
    run["model_calls"] = comments.model_calls
    record_checks(run, ci)
    removal = take_fix(log)
    if removal:
        run["merge_queue_removal"] = removal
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
        terms=github.terms,
        installed={toolchain.folder for toolchain in toolchains},
    )
    try:
        work.check_cancelled()
        hold(github, slug, pull_request, log)
        conflict = resolve_conflicts(work) if conflicted else None
        if conflict and waiting:
            # The work waits as before, and its notice tells the person who
            # commented what stopped it; left new, the comment would start the
            # same run at every call.
            mark_checked(log, work.comments, "addressed")
            run["failure"] = log_tail(conflict)
            log.finish_run("stalled", status="pr_open")
            print(conflict, file=sys.stderr)
            return 1
        unfinished = Unfinished(conflict) if conflict else run_rounds(work, trigger)
        open_requested(github, work, pull_request)
        work.check_cancelled()
        # Work that stalled, or did not finish again on resuming, is published
        # as a draft for a person to finish, unless there is nothing to show.
        # Otherwise the next call resumes it once more.
        if unfinished:
            run["failure"] = log_tail(unfinished.failure)
        if unfinished and not (
            (unfinished.stalled or trigger == "resume")
            and (pull_request or repository.changed_files())
        ):
            log.finish_run("failed", status="failed")
            print(unfinished.failure, file=sys.stderr)
            return 1
        with log.step("commit"):
            target = commit_work(work, pull_request, trigger)
        # A run that addresses review comments, CI failures, conflicts, or a
        # removal from the merge queue must change nothing else, and
        # unfinished work is not cleaned up.
        refactored = not (
            unfinished
            or comments.actionable
            or ci.failed
            or trigger in ("conflicts", "merge_queue")
        ) and refactor(work)
        log.set(status="publishing")
        pull_request = publish(
            work,
            github,
            target,
            refactored,
            unfinished.failure if unfinished else None,
        )
    except DailyBudgetError:
        run["failure"] = _DAILY_BUDGET_STOPPED
        log.finish_run(BUDGET, status="pr_open" if pull_request else "planned")
        print(
            f"{_DAILY_BUDGET_STOPPED} The work goes on at {daily_reset()}, "
            "when the UTC day ends, without a command."
        )
        return 0
    except CancelledError:
        log.finish_run("cancelled", status="pr_open" if pull_request else "planned")
        print(
            "Cancelled by `/wonka cancel`: nothing more was committed or pushed, "
            "and the work so far stays in the clone."
        )
        return 0
    except KeyboardInterrupt:
        log.finish_run(INTERRUPTED, status="pr_open" if pull_request else "planned")
        raise
    except BaseException as error:
        run["error"] = log_tail(str(error) or type(error).__name__)
        # Failed either way, so the next call resumes and pushes what was committed.
        log.finish_run(failed_outcome(error), status="failed")
        raise
    return _finish_run(work, pull_request, ci, unfinished)


def apply_held(reference: IssueReference, *, waiting: bool = False) -> int:
    """Carry the issue as far as its plan can go in one call.

    The caller holds the issue. `waiting` says the work stopped unfinished and
    waits for a person, so only a person's new comments on its pull request
    start its rounds. A trusted person's push only starts a re-check, and a
    conflict with the base branch only an update, as `update_stuck` says.
    """
    workspace = issue_workspace(reference)
    plan = workspace.store.plan(reference)
    if plan is None:
        raise ValueError(
            f"{reference.url} has no plan. Create it with `wonka plan "
            f"{reference.url}` first."
        )
    edit = f"`wonka plan --edit {reference.url}`"
    reason = refusal(plan)
    if reason is not None:
        raise ValueError(
            f"The plan refuses its issue: {reason} Replace it with a plan to "
            f"implement it with {edit}."
        )
    pieces = split(plan)
    if pieces is not None:
        print(
            "The plan splits the issue into these pull requests, which `wonka "
            f"work` files as sub-issues of it. Replace the `{SPLIT}` section "
            f"with an implementation plan with {edit} to implement it as "
            f"one:\n{pieces}",
            file=sys.stderr,
        )
        return 1
    log = IssueLog.load(workspace)
    # An open pull request goes on under a plan with nothing to code.
    if not has_open_pull_request(log.data) and _without_steps(plan, edit):
        return 1
    log.start_call()
    with recording(log.code_step), repository_scope():
        result = _apply(workspace, log, plan, waiting)
    log.settle_last_step()
    return result


def _without_steps(plan: str, edit: str) -> bool:
    """Say why a plan that leaves everything to a person or finds the issue
    already done is not carried out; return whether it is one."""
    tasks = person_only(plan)
    if tasks is not None:
        print(
            "The plan has no steps: it leaves everything to a person. Do these "
            f"by hand, or add steps with {edit} to implement it:\n{tasks}",
            file=sys.stderr,
        )
        return True
    evidence = already_done(plan)
    if evidence is not None:
        print(
            "The plan has no steps: it finds the issue already done. Close the "
            f"issue, or add steps with {edit} to implement it:\n{evidence}",
            file=sys.stderr,
        )
        return True
    return False


@explained
def run(args: argparse.Namespace) -> int:
    reference = IssueReference.read(args.issue, code_host())
    with workspace_store().hold(reference):
        code = apply_held(reference)
        finish(issue_workspace(reference), forge().terms)
        return code

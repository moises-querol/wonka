"""Implement a plan on the issue's branch and open its pull request."""

from __future__ import annotations

import argparse
import hashlib
import logging
import re
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from wonka.apply.amend import amend_criteria
from wonka.apply.bots import count_run, ignoring_bots, report_ignored
from wonka.apply.cancel import CancelledError, cancel_check
from wonka.apply.ci_review import CiReview, mark_reviewed, review_ci
from wonka.apply.comments import CommentCheck, check_comments, mark_checked
from wonka.apply.draft import (
    awaits_green,
    hold,
    merge,
    merge_lock,
    needs_retest,
    no_checks_passed,
    release,
)
from wonka.apply.learn import learn, learn_merged
from wonka.apply.publish import commit_work, publish
from wonka.apply.rebase import resolve_conflicts
from wonka.apply.refactor import discard_unfinished, refactor
from wonka.apply.rounds import Unfinished, run_rounds, run_tests
from wonka.apply.work import Work
from wonka.environment import (
    check_baseline,
    install_dependencies,
    recording,
    run_pytest,
)
from wonka.git import (
    Account,
    Check,
    Comment,
    GitError,
    GitHub,
    IssueReference,
    PullRequest,
    Repository,
    RepositoryReference,
    Trust,
    UnreachableError,
    is_passing,
)
from wonka.models import ModelSettings, is_unavailable
from wonka.plan.sections import TOO_LARGE, refusal, too_large
from wonka.profiles import planned_profile, read_merged_profile
from wonka.redact import log_tail
from wonka.serve.base import marker_label
from wonka.settings import (
    base_branch,
    branch_update,
    command_timeout,
    github_account,
    github_host,
    max_bot_runs,
    model_settings,
    prefix,
    status_label_prefix,
    trust,
)
from wonka.targets import branch_stem
from wonka.workspace import (
    INTERRUPTED,
    UNAVAILABLE,
    UPDATED,
    IssueLog,
    IssueWorkspace,
    StepTimes,
    deciding_runs,
    record_times,
)

_MAX_BRANCH_SLUG_CHARS = 50
logger = logging.getLogger(__name__)


def branch_name(stem: str, title: str) -> str:
    """Name the issue's branch after its `branch_stem` and its title."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    slug = slug[:_MAX_BRANCH_SLUG_CHARS].strip("-")
    return f"{stem}{slug or 'issue'}"


def _check_baseline(
    workspace: IssueWorkspace, repository: Repository, slug: str, log: IssueLog
) -> StepTimes | None:
    """Run the tests before any change, unless they passed on the same files.

    The clone does not differ from the base branch here, so the outcome
    depends only on that branch's files, its lock file among them; a pass is
    remembered by their tree for every issue that changes the repository
    `slug`. Returns the run's times, or None when it was skipped.
    """
    tree = repository.base_tree()
    record = workspace.baseline(slug)
    if record.is_file() and record.read_text(encoding="utf-8").strip() == tree:
        logger.debug("baseline: passed before on tree %s; not run again", tree[:12])
        return None
    logger.info("baseline: running the tests before any change")
    times: StepTimes = {}
    # No run exists yet to save the times into; the next one keeps them.
    with log.step("baseline"), record_times(times, lambda: None):
        check_baseline(repository.path, command_timeout())
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(f"{tree}\n", encoding="utf-8")
    return times


def plan_hash(plan: str) -> str:
    """Fingerprint a plan, so a later call can tell that it was edited."""
    return hashlib.sha256(plan.encode("utf-8")).hexdigest()


def _skips_baseline(github: GitHub, reference: IssueReference) -> bool:
    """Whether the issue's marker says the base branch's own checks fail."""
    return marker_label(status_label_prefix()) in github.issue_details(reference).labels


def _prepare_branch(
    repository: Repository, reference: IssueReference, log: IssueLog
) -> bool:
    """Switch to the issue's up-to-date branch and update it with the base one.

    The update rebases or merges, as `[github]` `branch_update` says. Returns
    whether it applied; one that conflicts is left for the run to resolve. A
    branch that already exists for the issue under Wonka's prefix is reused,
    even when the issue was renamed since, unless `/wonka plan` asked for a
    fresh start: then what the clone holds is dropped and the work starts on
    a branch no earlier work used. Branches outside the prefix belong to
    someone else and are never touched.
    """
    stem = branch_stem(prefix(), reference, log.code_slug)
    repository.fetch()
    repository.require_base()
    title = log.data["issue"]["title"]
    branch = log.data.get("branch")
    if not branch and log.data.get("fresh_branch"):
        repository.discard_changes()
        branch = _unused_branch(repository, branch_name(stem, title))
    elif not branch:
        branch = repository.find_branch(stem) or branch_name(stem, title)
    logger.debug("branch: %s", branch)
    repository.switch_to_branch(branch, log.data.get("head_commit"))
    log.data.pop("fresh_branch", None)
    log.set(branch=branch)
    return repository.update_onto_base(branch_update())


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
) -> tuple[Repository, bool]:
    """Return the issue's clone on its branch, with dependencies installed.

    The clone is of the repository the issue changes. Also returns whether
    the branch conflicts with the base branch.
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
    with log.step("branch"):
        discard_unfinished(repository, log)
        conflicted = not _prepare_branch(repository, reference, log)
    with log.step("install"):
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
    """Decide why this call has work to do, or return None when it has none.

    `/wonka apply` since the last run resumes the work even when its pull
    request is open with nothing new on it.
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
    ):
        return "resume"
    if comments:
        return "pr_comments"
    if checks:
        return "ci_failures"
    return "conflicts" if conflicted else None


def _passing(error: BaseException) -> bool:
    """Whether a third party stopped a run, for now, rather than the work."""
    return (
        isinstance(error, UnreachableError)
        or (isinstance(error, GitError) and is_passing(error))
        or is_unavailable(error)
    )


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


def _green(
    repository: Repository,
    pull_request: PullRequest | None,
    log: IssueLog,
    ci: CiReview,
) -> tuple[bool, str]:
    """Whether the pull request's head counts as green, and why not when it does not.

    Checks that could not be read are not judged. A head with no checks to
    report is judged from the log of the run that made it.
    """
    if pull_request is None or ci.unreadable or ci.has_checks:
        return ci.passed, ""
    return no_checks_passed(repository, pull_request, log)


def _merge_moved(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest,
    log: IssueLog,
) -> bool:
    """Merge a green pull request GitHub refused because its base or branch moved.

    The clone already holds the branch brought up to date with its base, so
    only the branch itself may be behind what GitHub has. Its green head still
    speaks for the branch when the base changed other files since it and
    neither side changed a lock file or a workflow; then the tests need not run
    again. Otherwise they do, and only a passing head is pushed and merged.

    Returns whether it merged. A merge GitHub refuses again raises, so the
    issue waits for a person instead of being retried for ever.
    """
    head = pull_request.head_commit
    with merge_lock(slug):
        if needs_retest(repository, head):
            print(
                "The base branch changed the files this branch changes, so the "
                "tests run again before the pull request is merged."
            )
            if run_pytest(repository.path, command_timeout()).returncode != 0:
                print(
                    "The tests fail after bringing the branch up to date, so the "
                    "pull request stays open.",
                    file=sys.stderr,
                )
                return False
        updated = repository.head_commit()
        if updated != head:
            repository.push()
            log.set(head_commit=updated)
        try:
            github.merge_pull_request(
                slug, pull_request.number, pull_request.title, updated
            )
        except GitError as error:
            raise GitError(
                f"GitHub refused the merge of {pull_request.url} even after the "
                f"branch was brought up to date with its base: {error}. A person "
                "has to merge it."
            ) from error
        log.set(status="merged")
    return True


def _report_idle(
    github: GitHub,
    repository: Repository,
    slug: str,
    pull_request: PullRequest | None,
    log: IssueLog,
    comments: CommentCheck,
    ci: CiReview,
    plan: str,
    yolo: bool = False,
) -> None:
    """Say why a call has nothing to do, marking a green draft ready and merging.

    A commit GitHub reports no checks for is judged by the log of the run that
    made it, and the condition that blocks it is printed. A pull request the
    policy merges is reported instead of the idle message; with `yolo`, one
    whose base or branch moved under it is brought up to date and merged.
    """
    # A pull request that is no longer open is still the one in the log.
    recorded = log.data.get("pull_request", {}).get("url", "none")
    url = pull_request.url if pull_request else recorded
    if comments.skipped:
        count = len(comments.skipped)
        print(f"Checked {count} new comment(s); none asks for a change.")
    if ci.pending:
        print(f"{len(ci.pending)} CI check(s) are still running.")
    passed, blocked = _green(repository, pull_request, log, ci)
    if release(github, repository, slug, pull_request, log, passed):
        evidence = "Every check passed" if ci.has_checks else "Its last run was clean"
        print(f"{evidence}; marked the pull request ready for review.")
        if yolo and pull_request is not None:
            # A `--yolo` run merges in this same call, so the pull request it
            # was just given is the ready one, not the marked draft.
            pull_request = replace(pull_request, draft=False)
    outcome = merge(
        github, repository, slug, pull_request, log, passed, plan, yolo=yolo
    )
    if outcome == "merged":
        print(f"Merged the pull request: {url}")
        return
    if outcome == "moved" and pull_request is not None:
        if _merge_moved(github, repository, slug, pull_request, log):
            print(f"Merged the pull request: {url}")
        return
    if blocked and pull_request and awaits_green(log, pull_request):
        print(f"Not marking the pull request ready or merging: {blocked}.")
    print(f"Nothing to do. Pull request: {url}")


def _finished(github: GitHub, workspace: IssueWorkspace, log: IssueLog) -> bool:
    """Check a recorded pull request before touching the clone.

    Return whether the issue is finished. Unfinished work that was merged is
    learned from first. A merge is recorded together with the pull request's
    merged profile or not at all, so a files read that fails is printed and
    leaves the record for a later call to retry.
    """
    recorded = log.data.get("pull_request")
    if not recorded:
        return False
    url = recorded["url"]
    if log.data.get("status") != "merged":
        state = github.pull_request_state(log.code_slug, recorded["number"])
        if state == "closed":
            log.set(status="closed")
            print(
                f"Pull request closed without merging: {url}. Reopen it on "
                "GitHub to continue the work, or delete the issue's folder "
                "and branch to start over."
            )
            return True
        if state == "open":
            if log.data.get("status") == "closed":
                log.set(status="pr_open")
            return False
        profile = read_merged_profile(
            github, log.code_slug, recorded["number"], workspace.root
        )
        if profile is None:
            return True
        log.set(status="merged", merged=profile)
    learn_merged(workspace, log)
    print(f"Pull request merged: {url}. Nothing more to do.")
    return True


def _finish_run(
    work: Work,
    pull_request: PullRequest,
    ci: CiReview,
    updated: bool,
    unfinished: Unfinished | None,
) -> int:
    """Record a run that pushed its work, say how it ended, and learn from it."""
    log = work.log
    mark_checked(log, work.comments, "addressed")
    if ci.failed:
        mark_reviewed(log, pull_request)
    log.finish_run(
        UPDATED if updated else "stalled" if unfinished else "published",
        status="pr_open",
        head_commit=work.repository.head_commit(),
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
    github: GitHub,
    workspace: IssueWorkspace,
    log: IssueLog,
    model: ModelSettings,
    slug: str,
    pull_request: PullRequest | None,
    plan: str,
    comments: CommentCheck,
    trusted: Trust,
) -> tuple[str, CommentCheck]:
    """Save what people's comments change in the plan; return it and the comments."""
    amended, calls = amend_criteria(
        github=github,
        model=model,
        slug=slug,
        pull_request=pull_request,
        plan=plan,
        comments=comments.actionable,
        trust=trusted,
    )
    if amended != plan:
        workspace.plan.write_text(amended, encoding="utf-8")
        # Wonka's own change is no edit of a person's, so it does not reapply the plan.
        if log.data.get("plan_sha256") == plan_hash(plan):
            log.set(plan_sha256=plan_hash(amended))
    return amended, replace(comments, model_calls=[*comments.model_calls, *calls])


def _apply(
    workspace: IssueWorkspace,
    log: IssueLog,
    plan: str,
    waiting: bool,
    yolo: bool = False,
) -> int:
    reference = IssueReference.parse(log.data["issue"]["url"], github_host())
    account = github_account()
    github = GitHub(account)
    if _finished(github, workspace, log):
        return 0
    repository, conflicted = _prepare_repository(workspace, reference, log, account)
    models = model_settings()
    slug = log.code_slug
    pull_request = github.find_pull_request(slug, repository.current_branch())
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
    ci = review_ci(github=github, slug=slug, pull_request=pull_request, log=log)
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
    if waiting:
        # The work stopped unfinished and waits for a person: only their new
        # comments on its pull request resume it, not CI, conflicts, or bots.
        comments = replace(
            comments,
            actionable=[comment for comment in comments.actionable if not comment.bot],
        )
        ci = replace(ci, failed=[])
        conflicted = False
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
        url = log.data.get("pull_request", {}).get("url", "")
        print(
            f"The work stopped unfinished; it goes on once a person comments on {url}."
        )
        return 0
    if trigger is None:
        _report_idle(
            github, repository, slug, pull_request, log, comments, ci, plan, yolo=yolo
        )
        return 0
    baseline = None
    if not repository.changed_files() and not _skips_baseline(github, reference):
        baseline = _check_baseline(workspace, repository, slug, log)

    run = log.begin_run(
        trigger,
        baseline,
        planned=planned_profile(plan, plan_sha256),
    )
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
        hold(github, slug, pull_request, log)
        conflict = resolve_conflicts(work) if conflicted else None
        updated = not conflict and _update_only(work, trigger)
        if conflict:
            unfinished: Unfinished | None = Unfinished(conflict)
        elif updated:
            unfinished = None
        else:
            unfinished = run_rounds(work, trigger)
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
    except KeyboardInterrupt:
        log.finish_run(INTERRUPTED, status="pr_open" if pull_request else "planned")
        raise
    except BaseException as error:
        run["error"] = log_tail(str(error) or type(error).__name__)
        # Failed either way, so the next call resumes and pushes what was committed.
        log.finish_run(UNAVAILABLE if _passing(error) else "error", status="failed")
        raise
    return _finish_run(work, pull_request, ci, updated, unfinished)


def apply_held(plan_path: Path, *, waiting: bool = False, yolo: bool = False) -> int:
    """Carry the issue of a plan as far as it can go in one call.

    The caller holds the issue's lock. `waiting` says the work stopped
    unfinished and waits for a person, so only a person's new comments on its
    pull request start a run. `yolo` merges every green pull request, whatever
    its plan says, and retries a merge whose base or branch moved.
    """
    plan_path = plan_path.resolve()
    plan = plan_path.read_text(encoding="utf-8")
    reason = refusal(plan)
    if reason is not None:
        raise ValueError(
            f"The plan refuses its issue: {reason} Replace {plan_path} with a "
            "plan to implement it."
        )
    split = too_large(plan)
    if split is not None:
        print(
            "The plan says the issue is too large for one pull request. Split "
            f"the issue into these smaller ones, or remove the `{TOO_LARGE}` "
            f"section from {plan_path} to implement it as one pull request:\n"
            f"{split}",
            file=sys.stderr,
        )
        return 1
    workspace = IssueWorkspace(plan_path.parent)
    log = IssueLog.load(workspace)
    log.start_call()
    with recording(log.code_step):
        result = _apply(workspace, log, plan, waiting, yolo)
    log.settle_last_step()
    return result


def run(args: argparse.Namespace) -> int:
    plan_path = Path(args.plan)
    with IssueWorkspace(plan_path.resolve().parent).lock():
        return apply_held(plan_path)

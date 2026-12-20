"""Plan and implement the labelled open issues of the selected repositories."""

from __future__ import annotations

import argparse
import contextvars
import logging
import os
import queue
import re
import sys
import threading
from contextlib import nullcontext
from datetime import UTC, datetime
from functools import partial
from itertools import groupby, takewhile

from langchain_core.exceptions import ModelTimeoutError

from wonka import bot, sandbox
from wonka.agent import StepLimitError
from wonka.apply.command import apply_held, plan_hash
from wonka.clean.retention import finish
from wonka.config import YOLO
from wonka.dependencies.record import waits
from wonka.git import (
    GitError,
    GitHub,
    IssueReference,
    LabelledIssue,
    RepositoryReference,
)
from wonka.model_errors import explained
from wonka.models import is_out_of_credit
from wonka.output import (
    about,
    is_stamped,
    prefixed_by_issue,
    print_error,
    print_issue,
)
from wonka.plan.command import plan_held
from wonka.plan.sections import already_done, person_only, pieces, refusal, split
from wonka.sandbox import podman
from wonka.settings import (
    auto_merge,
    draft_mode,
    github_account,
    github_repositories,
    label,
    max_open_pull_requests,
    max_tokens_per_repository_per_day,
    organisation,
    reset_yolo,
    set_yolo,
    trust,
    workspace_root,
    workspace_store,
)
from wonka.targets import (
    WorkspacePlans,
    new_issue_log,
)
from wonka.work.commands import take_commands
from wonka.work.credit import pause_reason, recording_outage
from wonka.work.endings import record_endings
from wonka.work.in_review import InReview, Place
from wonka.work.status import Situation, last_failure, publish
from wonka.work.sub_issues import (
    SubIssue,
    all_closed,
    file_pieces,
    tracker_reason,
    with_sub_issues,
)
from wonka.work.unchanged import CONTAINERS, WHOLE_RUN, UnchangedMessages, only_changes
from wonka.workspace.audit import deciding_runs
from wonka.workspace.budget import daily_reset, daily_tokens_spent
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import (
    BUDGET,
    OUT_OF_CREDIT,
    UNAVAILABLE,
    Log,
    has_open_pull_request,
)
from wonka.workspace.usage import record_usage

# Failures that concern one issue, so the next issue may still succeed. Others,
# such as a rejected API key, would fail every issue and stop the command.
_ISSUE_FAILURES = (GitError, OSError, ValueError, StepLimitError, ModelTimeoutError)
logger = logging.getLogger(__name__)
# Runs in a row that end unfinished before the work waits for a person.
_UNFINISHED_RUNS = 2
# Runs in a row a third party stopped before the work waits for a person: a
# failure wrongly taken as passing must not spend tokens on every call for ever.
_UNAVAILABLE_RUNS = 5
# Issues yolo mode runs at once without --workers: one per CPU would start
# dozens of agents on a large host, past provider rate limits and token budgets.
MAX_YOLO_WORKERS = 4
# What separates two items of a Markdown list, with the period before it.
_LIST_ITEM = re.compile(r"\.?\s*\n\s*(?:[-*+]|\d+[.)])\s+")
# How many parents up a sub-issue's label is looked for, as a split's pieces
# may be split again.
_MAX_PARENTS = 5


def _unfinished(log: Log) -> int:
    """Count the runs in a row, latest first, that ended without finishing."""
    runs = deciding_runs(log["runs"])
    return sum(
        1
        for _ in takewhile(
            lambda run: run["outcome"] not in ("published", "cancelled", BUDGET),
            reversed(runs),
        )
    )


def _gave_up(log: Log, plan: str) -> bool:
    """Whether the work on this plan stopped for a person to look at.

    It stops once a run published unfinished work as a draft, a second run in
    a row did not finish, or third parties stopped `_UNAVAILABLE_RUNS` runs in
    a row. `/wonka apply` since then tries once more, and a new plan starts
    over. A run the provider refused for lack of credit stops nothing, and is
    tried again, even if a person's comment or command started it.
    """
    if (
        not log["runs"]
        or log["runs"][-1]["outcome"] == OUT_OF_CREDIT
        or log.get("retry_after_run") == len(log["runs"])
        or log.get("plan_sha256") != plan_hash(plan)
    ):
        return False
    latest = (run["outcome"] for run in reversed(log["runs"]))
    unavailable = sum(
        1 for _ in takewhile(lambda outcome: outcome == UNAVAILABLE, latest)
    )
    if unavailable >= _UNAVAILABLE_RUNS:
        return True
    runs = deciding_runs(log["runs"])
    if not runs:
        return False
    return runs[-1]["outcome"] == "stalled" or _unfinished(log) >= _UNFINISHED_RUNS


def _has_label(github: GitHub, reference: IssueReference) -> bool:
    """Whether the issue still carries the label, as it did when it was listed.

    A sub-issue Wonka filed for a piece of a split follows its parent's label
    alone, so taking the parent's label off stops it even when a person
    labelled the sub-issue too.
    """
    plans = WorkspacePlans()
    for _ in range(_MAX_PARENTS + 1):
        filed = plans.filed_piece(reference)
        if filed is None:
            return label() in github.issue_details(reference).labels
        reference = filed.parent
    return False


def _lost_label(github: GitHub, reference: IssueReference) -> bool:
    """Whether the label is known to be gone; the step shows a read that failed."""
    try:
        return not _has_label(github, reference)
    except GitError:
        return False


def _open_log(
    github: GitHub, reference: IssueReference, workspace: IssueWorkspace
) -> IssueLog:
    """Return the issue's log, starting one the first time `work` takes it.

    The repositories its changes may go to are chosen then, from its labels;
    with several, its plan names the one it changes.
    """
    data = workspace.read_log()
    if data is not None and "issue" in data:
        return IssueLog(workspace, data)
    if data is None:
        workspace.write_log(new_issue_log(github.issue_details(reference)))
    return IssueLog.load(workspace)


def _next_step(
    github: GitHub,
    reference: IssueReference,
    workspace: IssueWorkspace,
    log: IssueLog,
    found: list[SubIssue],
) -> tuple[Situation, int]:
    """Take the issue's next step, as its log says: plan it once, then implement.

    A run that does not finish is resumed at the next step; when that one
    does not finish either, its work is published as a draft and waits for a
    person: their comment on the draft resumes it, as does `/wonka apply`,
    and `/wonka plan` starts over on a new branch. `/wonka cancel` holds the
    issue until `/wonka apply` or `/wonka plan`. An open pull request goes on
    under a plan that leaves everything to a person or finds the issue done,
    and the issue is not closed while it is open. A split's sub-issues, once
    filed, are left in `found` for the status comment.
    """
    if log.data.get("cancelled"):
        print("Cancelled by `/wonka cancel`; comment `/wonka apply` to go on.")
        return "cancelled", 0
    plan = workspace.store.plan(reference)
    if plan is None:
        logger.debug("issue #%d: no plan yet", reference.number)
        plan = plan_held(reference)
        log.reload()
    reason = refusal(plan)
    if reason is not None:
        print(
            f"The issue was refused: {reason} Comment `/wonka plan <guidance>` "
            "to plan it again."
        )
        return "refused", 0
    split_into = split(plan)
    if split_into is not None:
        return _split_step(github, reference, workspace, plan, split_into, found), 0
    kept = has_open_pull_request(log.data)
    tasks = person_only(plan)
    if tasks is not None and not kept:
        _print_person_only(reference, tasks)
        return "person_only", 0
    evidence = already_done(plan)
    if evidence is not None and not kept:
        print(
            "The issue is already done, so Wonka closes it. Comment `/wonka plan "
            f"<guidance>` to plan it again:\n{evidence}"
        )
        return "already_done", 0
    # Packages that wait for a person are what stopped the work, not its runs.
    waiting = _gave_up(log.data, plan) and not waits(log.data)
    if waiting and not log.data.get("pull_request"):
        print(
            "The work on the plan did not finish. Comment `/wonka apply` to try "
            "again, or `/wonka plan <guidance>` to plan again."
        )
        return "attention", 0
    # Unfinished work on a pull request goes on when a person comments there.
    code = apply_held(reference, waiting=waiting)
    log.reload()
    # A person's comment may have amended the plan.
    plan = _plan_text(workspace) or plan
    if waits(log.data):
        return "approval", code
    if log.data["runs"] and log.data["runs"][-1]["outcome"] == "cancelled":
        return "cancelled", code
    if log.data["runs"] and log.data["runs"][-1]["outcome"] == BUDGET:
        return "budget", code
    if _gave_up(log.data, plan):
        return "attention", code
    return ("retrying" if _unfinished(log.data) else "working"), code


def _print_person_only(reference: IssueReference, tasks: str) -> None:
    """Print what only a person can do; a log gets it on one line that ends with
    a link to the issue, whose status comment lists it all."""
    if is_stamped():
        listed = _LIST_ITEM.sub("; ", f"\n{tasks}").removeprefix("; ")
        print(f"Only a person can do this issue: {listed} {reference.url}")
        return
    print(
        "Only a person can do this issue. Do these by hand and close it, or "
        f"comment `/wonka plan <guidance>` to plan it again:\n{tasks}"
    )


def _split_step(
    github: GitHub,
    reference: IssueReference,
    workspace: IssueWorkspace,
    plan: str,
    split_into: str,
    found: list[SubIssue],
) -> Situation:
    """File a split's pieces as sub-issues, and say whether all are closed.

    A plan written before `## Split` lists its pieces in a form Wonka cannot
    file, so a person files them.
    """
    if not pieces(plan):
        print(
            "The plan splits the issue into these pull requests in a form Wonka "
            "cannot file. File them as issues, or comment `/wonka plan "
            f"<guidance>` to plan it again:\n{split_into}"
        )
        return "split"
    found[:] = file_pieces(github, reference, workspace)
    if all_closed(found):
        print("Every sub-issue is closed, so Wonka closes the issue.")
        return "sub_issues_closed"
    listed = "\n".join(
        f"- {sub.reference.url if sub.reference else 'not filed'}: {sub.piece.title}"
        for sub in found
    )
    print(f"The plan splits the issue into these sub-issues:\n{listed}")
    return "sub_issues"


def _close_done(
    github: GitHub, reference: IssueReference, workspace: IssueWorkspace, log: IssueLog
) -> None:
    """Close an issue its plan finds already done, once for each plan.

    An issue a person reopens stays open until a new plan.
    """
    plan = plan_hash(_plan_text(workspace) or "")
    if log.data.get("closed_as_done") == plan:
        return
    github.close_issue(reference.slug, reference.number)
    log.set(closed_as_done=plan)


def _plan_text(workspace: IssueWorkspace) -> str | None:
    return workspace.store.plan(workspace.issue)


def commands_step(github: GitHub, reference: IssueReference) -> int:
    """Acknowledge queued commands and update status without starting a step.

    A model account out of credit holds it back, as it does `step`: a
    `/wonka plan` command plans with the model.
    """
    if _paused(reference):
        return 0
    with recording_outage():
        return _work_on(github, reference, commands_only=True)


def _paused(reference: IssueReference) -> bool:
    """Whether an outage holds back the step of `serve` on the issue; print why."""
    reason = pause_reason()
    if reason is not None:
        # One print, so the steps of other threads never come between.
        print(
            reason if is_stamped() else f"Issue {reference.url}\n{reason}", flush=True
        )
    return reason is not None


def _resting(log: Log) -> Situation:
    """Return the situation of an issue whose step was not taken."""
    if log.get("cancelled"):
        return "cancelled"
    return "approval" if waits(log) else "working"


def _work_on(
    github: GitHub, reference: IssueReference, *, commands_only: bool = False
) -> int:
    """Act on the issue's commands, take its next step, and show its status."""
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    with workspace.store.hold(reference):
        log = _open_log(github, reference, workspace)
        replan = partial(plan_held, reference)
        trusted = trust()
        take_commands(github, reference, workspace, log, trusted, replan)
        found: list[SubIssue] = []
        try:
            if commands_only:
                situation: Situation = _resting(log.data)
                code = 0
            else:
                # The label may have been taken off since the issue was listed
                # or the step that takes it was queued.
                if not _has_label(github, reference):
                    print(f"Skipped: the issue has no '{label()}' label.")
                    return 0
                if reason := tracker_reason(github, reference):
                    print(reason)
                    return 0
                situation, code = _next_step(github, reference, workspace, log, found)
                if situation in ("already_done", "sub_issues_closed"):
                    _close_done(github, reference, workspace, log)
            if situation == "cancelled":
                # Act on the cancel that ended the run, so the hold starts now.
                take_commands(github, reference, workspace, log, trusted, replan)
                if not log.data.get("cancelled"):
                    situation = "working"
        except _ISSUE_FAILURES as error:
            log.reload()
            failure = str(error) or type(error).__name__
            waiting = not log.data.get("cancelled") and waits(log.data)
            stopped: Situation = "approval" if waiting else "error"
            publish(github, reference, log, _plan_text(workspace), stopped, failure)
            raise
        except Exception as error:
            if is_out_of_credit(error):
                log.reload()
                publish(github, reference, log, _plan_text(workspace), "out_of_credit")
            raise
        finally:
            # Planning spends tokens too, with or without an apply after it.
            log.reload()
            record_usage(workspace, log.data)
        publish(
            github,
            reference,
            log,
            _plan_text(workspace),
            situation,
            last_failure(log),
            found or None,
        )
        finish(workspace)
        return code


def _announce_bot_stop(github: GitHub, reference: IssueReference) -> None:
    """Say once, on the pull request, that bots' comments are ignored for now.

    The issue keeps its label: a person's comment or a new plan ends the stop.
    """
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    with workspace.store.hold(reference):
        log = workspace.read_log()
        if log is None or log.get("bot_stop") != "stopped":
            return
        recorded = log.get("pull_request")
        if recorded:
            text = (
                f"Wonka stopped answering comments from bots: {log.get('bot_runs', 0)} "
                "runs in a row were started only by them, as many as `[github]` "
                "`max_bot_runs` allows. It answers them again once it addresses "
                "a person's comment or a new plan."
            )
            github.add_comment(
                log["repository"],
                recorded["number"],
                bot.signed_reply(text, github.account.name()),
            )
        log["bot_stop"] = "announced"
        workspace.write_log(log)


def _open_blockers(github: GitHub, issue: LabelledIssue) -> tuple[IssueReference, ...]:
    """Look up blockers only when the listing says the issue has any."""
    reference = issue.reference
    blockers = github.open_blocking_issues(reference) if issue.total_blocked_by else ()
    logger.debug(
        "issue #%d: open blockers: %s",
        reference.number,
        [blocker.url for blocker in blockers],
    )
    return blockers


def _has_open_pull_request(reference: IssueReference) -> bool:
    """Whether the issue's last call left it with an open pull request."""
    log = IssueWorkspace.for_issue(workspace_root(), reference).read_log()
    return bool(log and has_open_pull_request(log))


def _display_blocker(blocker: IssueReference, slug: str) -> str:
    return f"#{blocker.number}" if blocker.slug == slug else blocker.url


def _waits_for_budget(
    reference: IssueReference, in_review: InReview, messages: UnchangedMessages | None
) -> bool:
    """Whether the issue's repository is at its daily budget.

    The first issue of a pass that waits for a repository's budget prints it;
    the others wait for the same thing.
    """
    daily = max_tokens_per_repository_per_day()
    if daily is None:
        return False
    changed = in_review.slug_of(reference)
    spent = daily_tokens_spent(workspace_store(), changed)
    if spent < daily:
        return False
    if in_review.first_at_budget(changed):
        if messages is not None:
            messages.concerns(changed)
        print(
            f"Waiting: issues changing {changed} spent {spent} tokens "
            "today, as many as [budget] max_tokens_per_repository_per_day "
            f"allows. They go on at {daily_reset()}, when the UTC day ends."
        )
    return True


def _take(
    github: GitHub,
    issue: LabelledIssue,
    in_review: InReview,
    messages: UnchangedMessages | None = None,
) -> bool:
    """Take one issue's next step unless it waits; return whether it failed.

    `in_review` holds the issues whose pull request is open and the places
    reserved under the limit; an issue that opens one takes its place.
    """
    reference = issue.reference
    try:
        if _waits_for_budget(reference, in_review, messages):
            return False
    except _ISSUE_FAILURES as error:
        print_error(reference, error)
        return True
    print_issue(reference)
    try:
        blockers = _open_blockers(github, issue)
        if blockers:
            displayed = [
                _display_blocker(blocker, reference.slug) for blocker in blockers
            ]
            print(f"Issue is blocked by: {', '.join(displayed)}")
            return False
        # An issue that lost its label only acts on its commands, so it must
        # not hold a place another issue could use meanwhile.
        if _lost_label(github, reference):
            place = Place(reference, "go", reference.slug)
            return _work_with_place(github, reference, place, in_review)
        place = in_review.take_place(reference)
        if place.outcome == "wait":
            print(
                f"Waiting: {place.open_pull_requests} of Wonka's pull requests are "
                f"open in {place.slug}, as many as [github] "
                "max_open_pull_requests allows."
            )
            return False
        return _work_with_place(github, reference, place, in_review)
    except _ISSUE_FAILURES as error:
        print(str(error) or type(error).__name__, file=sys.stderr)
        return True


def _work_with_place(
    github: GitHub,
    reference: IssueReference,
    place: Place,
    in_review: InReview,
) -> bool:
    """Work on the issue, giving its reserved place back once it has ended."""
    try:
        failed = _work_on(github, reference) != 0
        _announce_bot_stop(github, reference)
        return failed
    finally:
        in_review.finish(
            place, place.outcome == "reserved" and _has_open_pull_request(reference)
        )


def step(github: GitHub, reference: IssueReference) -> bool:
    """Take one issue's next step as `work` does; return whether it failed.

    Its blockers are always looked up, since no listing counted them. A
    model account out of credit holds it back, as it does a `work` pass.
    """
    if _paused(reference):
        return False
    with recording_outage():
        return _take(
            github,
            LabelledIssue(reference, total_blocked_by=1),
            InReview(github, max_open_pull_requests()),
        )


def _labelled_issues(
    github: GitHub, argument: str | None
) -> tuple[list[tuple[str, list[LabelledIssue]]], int]:
    """List the labelled issues of each selected repository, oldest first.

    A repository given as the argument wins over `[github]` `repositories`,
    which win over `[github]` `org`. Returns each repository with its issues,
    and how many listings failed; a failed listing is reported and skipped.
    """
    owner = None if argument or github_repositories() else organisation()
    if owner is not None:
        try:
            found = github.organisation_issues(owner, label())
        except _ISSUE_FAILURES as error:
            print(f"{owner}: {error or type(error).__name__}", file=sys.stderr)
            return [], 1
        ordered = sorted(
            found,
            key=lambda issue: (
                issue.reference.slug,
                issue.created_at,
                issue.reference.number,
            ),
        )
        grouped = groupby(ordered, key=lambda issue: issue.reference.slug)
        return [(slug, list(issues)) for slug, issues in grouped], 0
    slugs = (
        [RepositoryReference.from_slug(argument.strip()).slug]
        if argument
        else list(github_repositories())
    )
    listed: list[tuple[str, list[LabelledIssue]]] = []
    failures = 0
    for slug in slugs:
        try:
            listed.append((slug, list(github.labelled_issues(slug, label()))))
        except _ISSUE_FAILURES as error:
            print_error(slug, error)
            failures += 1
    return listed, failures


def _next_issue(pending: queue.Queue[LabelledIssue]) -> LabelledIssue | None:
    """Take the next issue to work on, or None once there are no more."""
    try:
        return pending.get_nowait()
    except queue.Empty:
        return None


def _take_reported(
    github: GitHub,
    issue: LabelledIssue,
    in_review: InReview,
    messages: UnchangedMessages | None,
) -> bool:
    """Take one issue's step, counting its own failure as one on stderr."""
    reference = issue.reference
    with about(reference):
        try:
            with messages.on(reference.url) if messages else nullcontext():
                return _take(github, issue, in_review, messages)
        except _ISSUE_FAILURES as error:
            print_error(reference, error)
            return True


class _Tally:
    """How a pass of issues is going: its failures, and the error that stops it.

    A fatal error would fail every issue, so the threads stop taking new ones,
    the ones already running end, and the error is raised after them.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.failures = 0
        self.fatal: Exception | KeyboardInterrupt | None = None

    def stopped(self) -> bool:
        with self.lock:
            return self.fatal is not None

    def failed(self) -> None:
        with self.lock:
            self.failures += 1

    def stop(self, error: Exception | KeyboardInterrupt) -> None:
        with self.lock:
            if self.fatal is None:
                self.fatal = error


def _take_each_issue(
    github: GitHub,
    issues: list[LabelledIssue],
    in_review: InReview,
    workers: int,
    messages: UnchangedMessages | None,
) -> int:
    """Take each issue's next step on `workers` threads; return how many failed.

    A fatal error stops the threads from taking more issues, lets the ones
    already running end, and is raised once they have.
    """
    pending: queue.Queue[LabelledIssue] = queue.Queue()
    for issue in issues:
        pending.put(issue)
    tally = _Tally()

    def take_next() -> None:
        try:
            while not tally.stopped():
                issue = _next_issue(pending)
                if issue is None:
                    return
                if _take_reported(github, issue, in_review, messages):
                    tally.failed()
        except (Exception, KeyboardInterrupt) as error:
            tally.stop(error)

    # A new thread starts with an empty context, so each gets a copy of this
    # one, which carries the sandbox's worker count.
    contexts = [contextvars.copy_context() for _ in range(workers)]
    threads = [
        threading.Thread(target=context.run, args=(take_next,), daemon=True)
        for context in contexts
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if tally.fatal is not None:
        raise tally.fatal
    return tally.failures


@explained
def run(args: argparse.Namespace) -> int:
    yolo = args.yolo or auto_merge() == YOLO
    if yolo and draft_mode() != "until-green":
        print(
            'Yolo mode needs [github] draft = "until-green" in the config file.',
            file=sys.stderr,
        )
        return 1
    token = set_yolo(yolo)
    try:
        return _run(args, yolo)
    finally:
        reset_yolo(token)


def _run(args: argparse.Namespace, yolo: bool) -> int:
    if not (args.repository or github_repositories() or organisation()):
        print(
            "Name a repository: `wonka work <owner>/<repository>`, or set "
            "[github] repositories or [github] org in the config file.",
            file=sys.stderr,
        )
        return 1
    store = workspace_store()
    with only_changes(store) as messages:
        failures = _pass(args, yolo, messages)
    store.record_pass(datetime.now(UTC))
    return 1 if failures else 0


def _print_on_pass(
    messages: UnchangedMessages | None, text: str, slug: str | None = None
) -> None:
    """Print why the pass takes no issue, about the repository `slug` if given."""
    with about(slug), messages.on(WHOLE_RUN) if messages else nullcontext():
        print(text)


def _pass(
    args: argparse.Namespace, yolo: bool, messages: UnchangedMessages | None
) -> int:
    """Take each labelled issue's next step; return how many failures it had."""
    reason = pause_reason()
    if reason is not None:
        _print_on_pass(messages, reason)
        return 0
    with messages.on(CONTAINERS) if messages else nullcontext():
        sandbox.remove_leftover_containers()
    github = GitHub(github_account())
    # Issues with an open pull request go on at the limit, as they bring it down.
    limit = None if yolo else max_open_pull_requests()
    in_review = InReview(github, limit)
    failures = record_endings(github, workspace_store(), in_review, messages)
    listed, unlisted_repositories = _labelled_issues(github, args.repository)
    failures += unlisted_repositories
    if not any(issues for _, issues in listed) and not failures:
        slug = listed[0][0] if len(listed) == 1 else None
        where = f" in {slug}" if slug else ""
        _print_on_pass(messages, f"No open issues labelled '{label()}'{where}.", slug)
        return 0
    if messages is not None:
        messages.forget(WHOLE_RUN)
    issues, unlisted = with_sub_issues(
        github, [issue for _, issues in listed for issue in issues]
    )
    for parent, error in unlisted:
        with about(parent):
            text = f"{parent.url}: {error or type(error).__name__}"
            print(f"Sub-issues of {text}", file=sys.stderr)
    failures += len(unlisted)
    default = min(os.cpu_count() or 1, MAX_YOLO_WORKERS) if yolo else 1
    workers = args.workers or default
    token = podman.set_workers(workers)
    try:
        with prefixed_by_issue(workers), recording_outage():
            failures += _take_each_issue(github, issues, in_review, workers, messages)
    finally:
        podman.reset_workers(token)
    return failures

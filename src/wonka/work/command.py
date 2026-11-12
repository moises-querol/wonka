"""Plan and implement the labelled open issues of the selected repositories."""

from __future__ import annotations

import argparse
import contextvars
import logging
import os
import queue
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from itertools import groupby, takewhile
from typing import Literal, TextIO

from langchain_core.exceptions import ModelTimeoutError

from wonka import bot, sandbox
from wonka.agent import StepLimitError
from wonka.apply.command import apply_held, plan_hash
from wonka.apply.work import settle_daily_spend
from wonka.config import YOLO
from wonka.git import (
    GitError,
    GitHub,
    IssueReference,
    LabelledIssue,
    RepositoryReference,
)
from wonka.models import is_out_of_credit
from wonka.plan.command import plan_held
from wonka.plan.sections import already_done, person_only, refusal, split
from wonka.sandbox import podman
from wonka.settings import (
    auto_merge,
    code_repositories,
    draft_mode,
    github_account,
    github_repositories,
    label,
    max_open_pull_requests,
    max_tokens_per_repository_per_day,
    organisation,
    prefix,
    reset_yolo,
    set_yolo,
    trust,
    workspace_root,
)
from wonka.targets import branch_issue, candidate_repositories, changes, new_issue_log
from wonka.work.commands import take_commands
from wonka.work.credit import pause_reason, recording_outage
from wonka.work.status import Situation, last_failure, publish
from wonka.workspace.audit import deciding_runs
from wonka.workspace.budget import daily_tokens_spent
from wonka.workspace.issue import IssueLog, IssueWorkspace
from wonka.workspace.log import (
    BUDGET,
    OUT_OF_CREDIT,
    UNAVAILABLE,
    Log,
    has_open_pull_request,
)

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
    """Whether the issue still carries the label, as it did when it was listed."""
    return label() in github.issue_details(reference).labels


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
    if workspace.read_log() is None:
        workspace.write_log(new_issue_log(github.issue_details(reference)))
    return IssueLog.load(workspace)


def _next_step(
    reference: IssueReference, workspace: IssueWorkspace, log: IssueLog
) -> tuple[Situation, int]:
    """Take the issue's next step, as its log says: plan it once, then implement.

    A run that does not finish is resumed at the next step; when that one
    does not finish either, its work is published as a draft and waits for a
    person: their comment on the draft resumes it, as does `/wonka apply`,
    and `/wonka plan` starts over on a new branch. `/wonka cancel` holds the
    issue until `/wonka apply` or `/wonka plan`. An open pull request goes on
    under a plan that leaves everything to a person or finds the issue done,
    and the issue is not closed while it is open.
    """
    if log.data.get("cancelled"):
        print("Cancelled by `/wonka cancel`; comment `/wonka apply` to go on.")
        return "cancelled", 0
    if not workspace.plan.is_file():
        logger.debug("issue #%d: no plan yet", reference.number)
        plan_held(reference)
        log.reload()
    plan = workspace.plan.read_text(encoding="utf-8")
    reason = refusal(plan)
    if reason is not None:
        print(
            f"The issue was refused: {reason} Comment `/wonka plan <guidance>` "
            "to plan it again."
        )
        return "refused", 0
    pieces = split(plan)
    if pieces is not None:
        print(
            "The plan splits the issue into these pull requests, which Wonka "
            "does not file yet. File them as issues, or comment `/wonka plan "
            f"<guidance>` to plan it as one pull request:\n{pieces}"
        )
        return "split", 0
    kept = has_open_pull_request(log.data)
    tasks = person_only(plan)
    if tasks is not None and not kept:
        print(
            "Only a person can do this issue. Do these by hand and close it, or "
            f"comment `/wonka plan <guidance>` to plan it again:\n{tasks}"
        )
        return "person_only", 0
    evidence = already_done(plan)
    if evidence is not None and not kept:
        print(
            "The issue is already done, so Wonka closes it. Comment `/wonka plan "
            f"<guidance>` to plan it again:\n{evidence}"
        )
        return "already_done", 0
    waiting = _gave_up(log.data, plan)
    if waiting and not log.data.get("pull_request"):
        print(
            "The work on the plan did not finish. Comment `/wonka apply` to try "
            "again, or `/wonka plan <guidance>` to plan again."
        )
        return "attention", 0
    # Unfinished work on a pull request goes on when a person comments there.
    code = apply_held(workspace.plan, waiting=waiting)
    log.reload()
    # A person's comment may have amended the plan.
    plan = workspace.plan.read_text(encoding="utf-8")
    if log.data["runs"] and log.data["runs"][-1]["outcome"] == "cancelled":
        return "cancelled", code
    if log.data["runs"] and log.data["runs"][-1]["outcome"] == BUDGET:
        return "budget", code
    if _gave_up(log.data, plan):
        return "attention", code
    return ("retrying" if _unfinished(log.data) else "working"), code


def _close_done(
    github: GitHub, reference: IssueReference, workspace: IssueWorkspace, log: IssueLog
) -> None:
    """Close an issue its plan finds already done, once for each plan.

    An issue a person reopens stays open until a new plan.
    """
    plan = plan_hash(workspace.plan.read_text(encoding="utf-8"))
    if log.data.get("closed_as_done") == plan:
        return
    github.close_issue(reference.slug, reference.number)
    log.set(closed_as_done=plan)


def _plan_text(workspace: IssueWorkspace) -> str | None:
    path = workspace.plan
    return path.read_text(encoding="utf-8") if path.is_file() else None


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
        print(f"Issue {reference.url}\n{reason}", flush=True)
    return reason is not None


def _work_on(
    github: GitHub, reference: IssueReference, *, commands_only: bool = False
) -> int:
    """Act on the issue's commands, take its next step, and show its status."""
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    with workspace.lock():
        log = _open_log(github, reference, workspace)
        replan = partial(plan_held, reference)
        trusted = trust()
        take_commands(github, reference, workspace, log, trusted, replan)
        try:
            if commands_only:
                situation: Situation = (
                    "cancelled" if log.data.get("cancelled") else "working"
                )
                code = 0
            else:
                # The label may have been taken off since the issue was listed
                # or the step that takes it was queued.
                if not _has_label(github, reference):
                    print(f"Skipped: the issue has no '{label()}' label.")
                    return 0
                situation, code = _next_step(reference, workspace, log)
                if situation == "already_done":
                    _close_done(github, reference, workspace, log)
            if situation == "cancelled":
                # Act on the cancel that ended the run, so the hold starts now.
                take_commands(github, reference, workspace, log, trusted, replan)
                if not log.data.get("cancelled"):
                    situation = "working"
        except _ISSUE_FAILURES as error:
            log.reload()
            failure = str(error) or type(error).__name__
            publish(github, reference, log, _plan_text(workspace), "error", failure)
            raise
        except Exception as error:
            if is_out_of_credit(error):
                log.reload()
                publish(github, reference, log, _plan_text(workspace), "out_of_credit")
            raise
        finally:
            # Planning spends tokens too, with or without an apply after it.
            log.reload()
            settle_daily_spend(workspace, log.data)
        publish(
            github,
            reference,
            log,
            _plan_text(workspace),
            situation,
            last_failure(log),
        )
        return code


def _announce_bot_stop(github: GitHub, reference: IssueReference) -> None:
    """Say once, on the pull request, that bots' comments are ignored for now.

    The issue keeps its label: a person's comment or a new plan ends the stop.
    """
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    with workspace.lock():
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


def _issues_in_review(github: GitHub, slug: str) -> set[IssueReference]:
    """Return the issues whose branch in the repository `slug` has an open
    pull request."""
    return {
        issue
        for pull_request in github.pull_requests(slug)
        if (issue := branch_issue(prefix(), pull_request.branch, slug, github.host))
    }


@dataclass(frozen=True)
class _Place:
    """An issue's room under the pull-request limit: a place, or a reason to wait."""

    reference: IssueReference
    outcome: Literal["go", "wait", "reserved"]
    slug: str = ""
    open_pull_requests: int = 0


class _InReview:
    """The issues with an open pull request, per repository they change.

    Each repository's pull requests are listed once, the first time an issue
    that changes it is taken. An issue without an open pull request reserves a
    place under the limit before it starts and gives it back when it ends, so
    issues taken at once share the limit instead of each seeing it as reached.
    """

    def __init__(self, github: GitHub, limit: int | None) -> None:
        self.github = github
        self.limit = limit
        self.lock = threading.Lock()
        self.found: dict[str, set[IssueReference]] = {}
        self.reserved: dict[str, int] = {}

    def take_place(self, reference: IssueReference) -> _Place:
        """Take a place under the limit, or say the issue has to wait for one."""
        slug = self.slug_of(reference)
        found = self._in_review(slug)
        with self.lock:
            if reference in found:
                return _Place(reference, "go", slug)
            reserved = self.reserved.get(slug, 0)
            if self.limit is not None and len(found) + reserved >= self.limit:
                return _Place(reference, "wait", slug, len(found))
            self.reserved[slug] = reserved + 1
            return _Place(reference, "reserved", slug)

    def finish(self, place: _Place, has_open_pr: bool) -> None:
        """Give back a reserved place, recording the pull request it opened."""
        with self.lock:
            if place.outcome == "reserved":
                self.reserved[place.slug] -= 1
            if has_open_pr:
                self.found.setdefault(place.slug, set()).add(place.reference)

    def slug_of(self, reference: IssueReference) -> str:
        """The repository `reference` changes, as its log or its labels say."""
        log = IssueWorkspace.for_issue(workspace_root(), reference).read_log()
        if log:
            return log["repository"]
        if code_repositories():
            return candidate_repositories(self.github.issue_details(reference))[0]
        return reference.slug

    def _in_review(self, slug: str) -> set[IssueReference]:
        """The issues with an open pull request in `slug`, listed once."""
        with self.lock:
            found = self.found.get(slug)
        if found is not None:
            return found
        found = _issues_in_review(self.github, slug)
        with self.lock:
            return self.found.setdefault(slug, found)


def _has_open_pull_request(reference: IssueReference) -> bool:
    """Whether the issue's last call left it with an open pull request."""
    log = IssueWorkspace.for_issue(workspace_root(), reference).read_log()
    return bool(log and has_open_pull_request(log))


def _display_blocker(blocker: IssueReference, slug: str) -> str:
    return f"#{blocker.number}" if blocker.slug == slug else blocker.url


def _take(github: GitHub, issue: LabelledIssue, in_review: _InReview) -> bool:
    """Take one issue's next step unless it waits; return whether it failed.

    `in_review` holds the issues whose pull request is open and the places
    reserved under the limit; an issue that opens one takes its place.
    """
    reference = issue.reference
    print(f"Issue {reference.url}", flush=True)
    try:
        blockers = _open_blockers(github, issue)
        if blockers:
            displayed = [
                _display_blocker(blocker, reference.slug) for blocker in blockers
            ]
            print(f"Issue is blocked by: {', '.join(displayed)}")
            return False
        daily = max_tokens_per_repository_per_day()
        if daily is not None:
            changed = in_review.slug_of(reference)
            workspace = IssueWorkspace.for_issue(workspace_root(), reference)
            spent = daily_tokens_spent(workspace, changed)
            if spent >= daily:
                print(
                    f"Waiting: issues changing {changed} spent {spent} tokens "
                    "today, as many as [budget] max_tokens_per_repository_per_day "
                    "allows. They go on tomorrow, in UTC."
                )
                return False
        # An issue that lost its label only acts on its commands, so it must
        # not hold a place another issue could use meanwhile.
        if _lost_label(github, reference):
            place = _Place(reference, "go", reference.slug)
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
    place: _Place,
    in_review: _InReview,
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
            _InReview(github, max_open_pull_requests()),
        )


def issues_in_review(github: GitHub, slug: str) -> list[IssueReference]:
    """Return the labelled issues with an open pull request in the repository
    `slug`, ordered by repository and number.

    The issues may be in other repositories, when their changes go to `slug`.
    """
    in_review = {
        issue for issue in _issues_in_review(github, slug) if changes(issue, slug)
    }
    labelled = [
        issue.reference
        for issue_slug in sorted({issue.slug for issue in in_review})
        for issue in github.labelled_issues(issue_slug, label())
    ]
    return [reference for reference in labelled if reference in in_review]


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
            print(f"{slug}: {error or type(error).__name__}", file=sys.stderr)
            failures += 1
    return listed, failures


_current_issue = threading.local()


def _issue_prefix() -> str:
    """Return the issue this worker thread works on, ready to print in front."""
    reference = getattr(_current_issue, "reference", None)
    return f"{reference.slug}#{reference.number}: " if reference is not None else ""


def _set_current_issue(reference: IssueReference | None) -> None:
    _current_issue.reference = reference


class _PrefixedOutput:
    """Write each line with the issue the current worker thread works on."""

    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        self._lock = threading.Lock()
        self._at_line_start = True

    def write(self, text: str) -> int:
        with self._lock:
            for number, part in enumerate(text.split("\n")):
                if number:
                    self.stream.write("\n")
                    self._at_line_start = True
                self._write(part)
        return len(text)

    def _write(self, part: str) -> None:
        """Write one line's text, in front of it the issue the thread works on."""
        if not part:
            return
        if self._at_line_start:
            self.stream.write(_issue_prefix())
            self._at_line_start = False
        self.stream.write(part)

    def flush(self) -> None:
        self.stream.flush()

    def isatty(self) -> bool:
        return self.stream.isatty()

    def __getattr__(self, name: str) -> object:
        return getattr(self.stream, name)


class _IssuePrefixFilter(logging.Filter):
    """Put the issue a worker thread works on in front of each log message."""

    def filter(self, record: logging.LogRecord) -> bool:
        prefix = _issue_prefix()
        if prefix:
            record.msg = f"{prefix}{record.msg}"
        return True


def _stdout_handler() -> logging.StreamHandler | None:
    """Return the handler that writes Wonka's steps to stdout, if any."""
    return next(
        (
            handler
            for handler in logging.getLogger("wonka").handlers
            if isinstance(handler, logging.StreamHandler)
            and handler.stream is sys.stdout
        ),
        None,
    )


@contextmanager
def _prefixed_by_issue(workers: int) -> Iterator[None]:
    """Prefix each line with the issue it concerns when several run at once."""
    if workers < 2:
        yield
        return
    stream = sys.stdout
    handler = _stdout_handler()
    prefix_filter = _IssuePrefixFilter()
    sys.stdout = _PrefixedOutput(stream)
    if handler is not None:
        handler.addFilter(prefix_filter)
    try:
        yield
    finally:
        sys.stdout = stream
        if handler is not None:
            handler.removeFilter(prefix_filter)


def _next_issue(pending: queue.Queue[LabelledIssue]) -> LabelledIssue | None:
    """Take the next issue to work on, or None once there are no more."""
    try:
        return pending.get_nowait()
    except queue.Empty:
        return None


def _take_reported(github: GitHub, issue: LabelledIssue, in_review: _InReview) -> bool:
    """Take one issue's step, counting its own failure as one on stderr."""
    _set_current_issue(issue.reference)
    try:
        return _take(github, issue, in_review)
    except _ISSUE_FAILURES as error:
        print(
            f"{issue.reference.slug}: {error or type(error).__name__}", file=sys.stderr
        )
        return True
    finally:
        _set_current_issue(None)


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
    in_review: _InReview,
    workers: int,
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
                if _take_reported(github, issue, in_review):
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
    reason = pause_reason()
    if reason is not None:
        print(reason)
        return 0
    sandbox.remove_leftover_containers()
    github = GitHub(github_account())
    # Issues with an open pull request go on at the limit, as they bring it down.
    limit = None if yolo else max_open_pull_requests()
    in_review = _InReview(github, limit)
    listed, failures = _labelled_issues(github, args.repository)
    if not any(issues for _, issues in listed) and not failures:
        where = f" in {listed[0][0]}" if len(listed) == 1 else ""
        print(f"No open issues labelled '{label()}'{where}.")
        return 0
    issues = [issue for _, issues in listed for issue in issues]
    default = min(os.cpu_count() or 1, MAX_YOLO_WORKERS) if yolo else 1
    workers = args.workers or default
    token = podman.set_workers(workers)
    try:
        with _prefixed_by_issue(workers), recording_outage():
            failures += _take_each_issue(github, issues, in_review, workers)
    finally:
        podman.reset_workers(token)
    return 1 if failures else 0

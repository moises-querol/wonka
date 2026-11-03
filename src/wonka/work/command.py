"""Plan and implement the labelled open issues of the selected repositories."""

from __future__ import annotations

import argparse
import contextvars
import logging
import os
import queue
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from itertools import groupby, takewhile
from typing import Literal, TextIO

from langchain_core.exceptions import ModelTimeoutError

from wonka import bot, sandbox
from wonka.agent import StepLimitError
from wonka.apply.ci_review import review_ci
from wonka.apply.command import apply_held, plan_hash
from wonka.apply.draft import mergeable
from wonka.git import (
    Comment,
    GitError,
    GitHub,
    IssueReference,
    LabelledIssue,
    PullRequest,
    Repository,
    RepositoryReference,
)
from wonka.plan.command import plan_held
from wonka.plan.sections import for_a_person, refusal, too_large
from wonka.sandbox import podman
from wonka.settings import (
    base_branch,
    code_repositories,
    command_timeout,
    draft_mode,
    github_account,
    label,
    max_open_pull_requests,
    organisation,
    prefix,
    repositories,
    sandbox_image,
    trust,
    workspace_root,
)
from wonka.targets import branch_issue, changes, code_repository
from wonka.work.commands import take_commands
from wonka.work.status import Situation, last_failure, publish
from wonka.workspace import (
    UNAVAILABLE,
    IssueLog,
    IssueWorkspace,
    Log,
    deciding_runs,
    new_log,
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
# How long a `--yolo` run waits before it looks at the issues again: a check
# still running may have finished, and an issue's blocker may have closed.
_YOLO_POLL_SECONDS = 30
# What `--yolo` tells the planning agent when it plans a too-large issue once
# more, so that the new plan fits one pull request.
_ONE_PULL_REQUEST = Comment(
    id=0,
    kind="conversation",
    author="wonka[bot]",
    association="OWNER",
    body="Plan this as one pull request.",
    updated_at="",
)


def _unfinished(log: Log) -> int:
    """Count the runs in a row, latest first, that ended without finishing."""
    runs = deciding_runs(log["runs"])
    return sum(
        1
        for _ in takewhile(
            lambda run: run["outcome"] not in ("published", "cancelled"),
            reversed(runs),
        )
    )


def _gave_up(log: Log, plan: str) -> bool:
    """Whether the work on this plan stopped for a person to look at.

    It stops once a run published unfinished work as a draft, a second run in
    a row did not finish, or third parties stopped `_UNAVAILABLE_RUNS` runs in
    a row. `/wonka apply` since then tries once more, and a new plan starts
    over.
    """
    if (
        not log["runs"]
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


def _open_log(
    github: GitHub, reference: IssueReference, workspace: IssueWorkspace
) -> IssueLog:
    """Return the issue's log, starting one the first time `work` takes it.

    The repository its changes go to is chosen then, from its labels.
    """
    if workspace.read_log() is None:
        issue = github.issue_details(reference)
        workspace.write_log(
            new_log(
                code_repository(issue),
                {
                    "url": reference.url,
                    "number": reference.number,
                    "title": issue.title,
                },
            )
        )
    return IssueLog.load(workspace)


def _next_step(
    reference: IssueReference,
    workspace: IssueWorkspace,
    log: IssueLog,
    yolo: bool = False,
) -> tuple[Situation, int]:
    """Take the issue's next step, as its log says: plan it once, then implement.

    A run that does not finish is resumed at the next step; when that one
    does not finish either, its work is published as a draft and waits for a
    person: their comment on the draft resumes it, as does `/wonka apply`,
    and `/wonka plan` starts over on a new branch. `/wonka cancel` holds the
    issue until `/wonka apply` or `/wonka plan`. With `yolo`, a too-large
    plan is planned once more as one pull request before it needs a person.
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
    split = too_large(plan)
    if split is not None and _replanned_once(reference, workspace, log, yolo):
        log.reload()
        plan = workspace.plan.read_text(encoding="utf-8")
        reason = refusal(plan)
        if reason is not None:
            print(
                f"The issue was refused again: {reason} Comment "
                "`/wonka plan <guidance>` to plan it again."
            )
            return "refused", 0
        split = too_large(plan)
    if split is not None:
        print(
            "The issue is too large for one pull request. Split it into these "
            f"smaller issues, or comment `/wonka plan <guidance>` to plan it "
            f"as one pull request:\n{split}"
        )
        return "too_large", 0
    waiting = _gave_up(log.data, plan)
    if waiting and not log.data.get("pull_request"):
        print(
            "The work on the plan did not finish. Comment `/wonka apply` to try "
            "again, or `/wonka plan <guidance>` to plan again."
        )
        return "attention", 0
    # Unfinished work on a pull request goes on when a person comments there.
    code = apply_held(workspace.plan, waiting=waiting, yolo=yolo)
    log.reload()
    # A person's comment may have amended the plan.
    plan = workspace.plan.read_text(encoding="utf-8")
    if log.data["runs"] and log.data["runs"][-1]["outcome"] == "cancelled":
        return "cancelled", code
    if _gave_up(log.data, plan):
        return "attention", code
    return ("retrying" if _unfinished(log.data) else "working"), code


def _replanned_once(
    reference: IssueReference, workspace: IssueWorkspace, log: IssueLog, yolo: bool
) -> bool:
    """Plan a too-large issue once more as one pull request, if `yolo` runs.

    Returns whether a new plan was written. The plan's fingerprint is recorded
    first, so a planner that again finds the issue too large is not called
    again for the same plan; it then needs a person.
    """
    if not yolo:
        return False
    plan = workspace.plan.read_text(encoding="utf-8")
    if log.data.get("yolo_replanned") == plan_hash(plan):
        return False
    log.set(yolo_replanned=plan_hash(plan))
    print("Planning the issue again as one pull request.")
    plan_held(reference, guidance=_ONE_PULL_REQUEST)
    return True


def _plan_text(workspace: IssueWorkspace) -> str | None:
    path = workspace.plan
    return path.read_text(encoding="utf-8") if path.is_file() else None


def commands_step(github: GitHub, reference: IssueReference) -> int:
    """Acknowledge queued commands and update status without starting a step."""
    return _work_on(github, reference, commands_only=True)


def _work_on(
    github: GitHub,
    reference: IssueReference,
    *,
    commands_only: bool = False,
    run: _YoloRun | None = None,
) -> int:
    """Act on the issue's commands, take its next step, and show its status.

    `run` is the `--yolo` run that takes it, if one does.
    """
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
                situation, code = _next_step(
                    reference, workspace, log, yolo=run is not None
                )
            if situation == "cancelled":
                # Act on the cancel that ended the run, so the hold starts now.
                take_commands(github, reference, workspace, log, trusted, replan)
                if not log.data.get("cancelled"):
                    situation = "working"
        except _ISSUE_FAILURES as error:
            log.reload()
            failure = str(error) or type(error).__name__
            if run is not None:
                run.record(reference, failure=failure)
            publish(github, reference, log, _plan_text(workspace), "error", failure)
            raise
        if run is not None:
            run.record(reference, situation=situation)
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
        """Take a place under the limit, or say the issue has to wait for one.

        A limit of None, as `--yolo` runs without one, never makes an issue
        wait; the open pull requests are still listed, so a later pass sees
        the ones that opened in an earlier one.
        """
        slug = self._repository(reference)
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

    def _repository(self, reference: IssueReference) -> str:
        """The repository `reference` changes, as its log or its labels say."""
        log = IssueWorkspace.for_issue(workspace_root(), reference).read_log()
        if log:
            return log["repository"]
        if code_repositories():
            return code_repository(self.github.issue_details(reference))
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
    return bool(log and log.get("pull_request") and log.get("status") == "pr_open")


@dataclass
class _Standing:
    """How one issue of a `--yolo` run stands: what its last step did, and why not."""

    situation: Situation | None = None
    failure: str = ""


class _YoloRun:
    """What one `wonka work --yolo` run keeps as it takes pass after pass.

    A step given one acts as the flag says; without one it acts as it always
    did. Worker threads record how each issue stands, so the report printed at
    the end says what each one needs without working on it again.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.standings: dict[IssueReference, _Standing] = {}
        self.blocked: set[IssueReference] = set()

    def start_pass(self) -> None:
        """Forget the blockers of the pass before, which this one lists again."""
        with self.lock:
            self.blocked.clear()

    def record(
        self,
        reference: IssueReference,
        *,
        situation: Situation | None = None,
        failure: str | None = None,
        blocked: bool | None = None,
    ) -> None:
        """Keep how the issue stands after a step, or that it waits for a blocker."""
        with self.lock:
            standing = self.standings.setdefault(reference, _Standing())
            if situation is not None:
                standing.situation = situation
            if failure is not None:
                standing.failure = failure
            if blocked is not None:
                if blocked:
                    self.blocked.add(reference)
                else:
                    self.blocked.discard(reference)

    def could_progress(self, github: GitHub) -> bool:
        """Whether a later pass could still finish one of the issues.

        A blocked issue may lose its blocker, and a pull request whose checks
        are still running may pass them, which is all Wonka then waits for.
        """
        with self.lock:
            blocked = bool(self.blocked)
            taken = list(self.standings)
        return blocked or any(_awaits_checks(github, issue) for issue in taken)

    def outcomes(self, github: GitHub) -> list[tuple[IssueReference, str, str]]:
        """Return each issue, how it stands, and why when it needs a person."""
        with self.lock:
            standings = dict(self.standings)
        return [
            (issue, *_standing(github, issue, standing))
            for issue, standing in standings.items()
        ]


def _awaits_checks(github: GitHub, reference: IssueReference) -> bool:
    """Whether a later pass could merge the issue's pull request once its checks pass.

    Only a pull request Wonka may merge counts: one a person changed, or a
    review one asks to change, waits for that person whatever its checks do.
    """
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    log = workspace.read_log()
    branch = log.get("branch") if log else None
    if not log or log.get("status") != "pr_open" or not branch:
        return False
    slug = log["repository"]
    pull_request = github.find_pull_request(slug, branch)
    if pull_request is None:
        return False
    ci = review_ci(
        github=github,
        slug=slug,
        pull_request=pull_request,
        log=IssueLog(workspace, log),
    )
    if not ci.pending:
        return False
    try:
        return _merge_blocker(github, workspace, log, pull_request) is None
    except GitError as error:
        logger.debug(
            "issue #%d: could not tell if it may merge: %s", reference.number, error
        )
        return False


def _merge_blocker(
    github: GitHub,
    workspace: IssueWorkspace,
    log: Log,
    pull_request: PullRequest | None,
) -> str | None:
    """Say what keeps the issue's green pull request open, or None when it may merge.

    Reads the clone that holds the branch, and the plan the issue's work
    follows, which `mergeable` judges the pull request by.
    """
    repository = Repository(workspace.repository, command_timeout(), base=base_branch())
    return mergeable(
        github,
        repository,
        log["repository"],
        pull_request,
        IssueLog(workspace, log),
        _plan_text(workspace) or "",
        yolo=True,
    )


def _open_reason(github: GitHub, workspace: IssueWorkspace, log: Log) -> str | None:
    """Say why the issue's open pull request needs a person, or None to leave it open.

    Checks still running are not a reason: the run waits for them and looks
    again, so the issue is reported as open instead.
    """
    pull_request = github.find_pull_request(log["repository"], log.get("branch") or "")
    try:
        return _merge_blocker(github, workspace, log, pull_request)
    except GitError as error:
        return f"its pull request cannot be read: {error}"


def _standing(
    github: GitHub, reference: IssueReference, standing: _Standing
) -> tuple[str, str]:
    """Say how an issue of a `--yolo` run stands, and why when it needs a person."""
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    log = workspace.read_log()
    status = log.get("status") if log else None
    if status == "merged":
        return "merged", ""
    if standing.failure:
        return "needs a person", standing.failure
    if status == "closed":
        return "needs a person", "its pull request was closed without merging"
    reasons: dict[Situation, str] = {
        "refused": "its plan refuses the issue",
        "too_large": "its plan is too large for one pull request",
        "attention": "the work did not finish",
        "cancelled": "`/wonka cancel` holds it",
    }
    situation = standing.situation
    if situation is not None and situation in reasons:
        return "needs a person", reasons[situation]
    if status == "pr_open" and log is not None:
        reason = _open_reason(github, workspace, log)
        return ("needs a person", reason) if reason else ("open", "")
    return "needs a person", "the work is not finished"


def _for_a_person_steps(reference: IssueReference) -> list[str]:
    """Return the steps a merged plan left to a person, which nobody acted on."""
    plan = _plan_text(IssueWorkspace.for_issue(workspace_root(), reference))
    section = for_a_person(plan) if plan else None
    return [
        line.strip()
        for line in (section or "").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _outcomes(run: _YoloRun, failures: int, github: GitHub) -> int:
    """Print how each issue of a `--yolo` run stands, and return the command's code.

    A merge whose plan leaves steps to a person lists them, since the flag
    merged them without one reading them.
    """
    needs_a_person = False
    for reference, outcome, reason in run.outcomes(github):
        line = f"Issue {reference.url}: {outcome}"
        print(f"{line} ({reason})" if reason else line)
        if outcome == "needs a person":
            needs_a_person = True
        elif outcome == "merged":
            for step in _for_a_person_steps(reference):
                print(f"  left to a person: {step}")
    return 1 if failures or needs_a_person else 0


def _display_blocker(blocker: IssueReference, slug: str) -> str:
    return f"#{blocker.number}" if blocker.slug == slug else blocker.url


def _take(
    github: GitHub,
    issue: LabelledIssue,
    in_review: _InReview,
    run: _YoloRun | None = None,
) -> bool:
    """Take one issue's next step unless it waits; return whether it failed.

    `in_review` holds the issues whose pull request is open and the places
    reserved under the limit; an issue that opens one takes its place. `run`
    is the `--yolo` run that keeps how the issue stands.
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
            if run is not None:
                run.record(reference, blocked=True)
            return False
        if run is not None:
            run.record(reference, blocked=False)
        place = in_review.take_place(reference)
        if place.outcome == "wait":
            print(
                f"Waiting: {place.open_pull_requests} of Wonka's pull requests are "
                f"open in {place.slug}, as many as [github] "
                "max_open_pull_requests allows."
            )
            return False
        return _work_with_place(github, reference, place, in_review, run)
    except _ISSUE_FAILURES as error:
        print(str(error) or type(error).__name__, file=sys.stderr)
        if run is not None:
            run.record(reference, failure=str(error) or type(error).__name__)
        return True


def _work_with_place(
    github: GitHub,
    reference: IssueReference,
    place: _Place,
    in_review: _InReview,
    run: _YoloRun | None = None,
) -> bool:
    """Work on the issue, giving its reserved place back once it has ended."""
    try:
        failed = _work_on(github, reference, run=run) != 0
        _announce_bot_stop(github, reference)
        if failed and run is not None:
            run.record(reference, failure="its step failed; the output says why")
        return failed
    finally:
        in_review.finish(
            place, place.outcome == "reserved" and _has_open_pull_request(reference)
        )


def step(github: GitHub, reference: IssueReference) -> bool:
    """Take one issue's next step as `work` does; return whether it failed.

    Its blockers are always looked up, since no listing counted them.
    """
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


def _listed_issues(
    listed: list[tuple[str, list[LabelledIssue]]],
) -> list[LabelledIssue]:
    """Return every issue of a listing, one repository after another."""
    return [issue for _, issues in listed for issue in issues]


def _labelled_issues(
    github: GitHub, argument: str | None
) -> tuple[list[tuple[str, list[LabelledIssue]]], int]:
    """List the labelled issues of each selected repository, oldest first.

    A repository given as the argument wins over `[github]` `repositories`,
    which win over `[github]` `org`. Returns each repository with its issues,
    and how many listings failed; a failed listing is reported and skipped.
    """
    owner = None if argument or repositories() else organisation()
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
        else list(repositories())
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


def _take_reported(
    github: GitHub,
    issue: LabelledIssue,
    in_review: _InReview,
    run: _YoloRun | None = None,
) -> bool:
    """Take one issue's step, counting its own failure as one on stderr."""
    _set_current_issue(issue.reference)
    try:
        return _take(github, issue, in_review, run)
    except _ISSUE_FAILURES as error:
        print(
            f"{issue.reference.slug}: {error or type(error).__name__}", file=sys.stderr
        )
        if run is not None:
            run.record(issue.reference, failure=str(error) or type(error).__name__)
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
    run: _YoloRun | None = None,
) -> int:
    """Take each issue's next step on `workers` threads; return how many failed.

    A fatal error stops the threads from taking more issues, lets the ones
    already running end, and is raised once they have. `run` is the `--yolo`
    run whose report keeps how each issue stands.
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
                if _take_reported(github, issue, in_review, run):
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


def _take_every_pass(
    github: GitHub,
    argument: str | None,
    listed: list[tuple[str, list[LabelledIssue]]],
    in_review: _InReview,
    workers: int,
) -> tuple[int, _YoloRun]:
    """Take pass after pass of the labelled issues until none can progress.

    Each pass lists the issues again, so one whose blocker closed is taken in
    a later pass, and waits `_YOLO_POLL_SECONDS` before it, so that a check
    still running on a pull request Wonka may merge is looked up again.
    Returns how many issues failed, and how each one stands.
    """
    run = _YoloRun()
    failures = 0
    while True:
        run.start_pass()
        issues = _listed_issues(listed)
        failures += _take_each_issue(github, issues, in_review, workers, run)
        if not run.could_progress(github):
            return failures, run
        logger.debug(
            "yolo: waiting %d seconds before the next pass", _YOLO_POLL_SECONDS
        )
        time.sleep(_YOLO_POLL_SECONDS)
        listed, badly_listed = _labelled_issues(github, argument)
        failures += badly_listed


def run(args: argparse.Namespace) -> int:
    yolo = bool(args.yolo)
    if yolo and draft_mode() != "until-green":
        print(
            '`--yolo` needs [github] draft = "until-green": it merges pull '
            "requests whose draft state Wonka manages.",
            file=sys.stderr,
        )
        return 1
    if not (args.repository or repositories() or organisation()):
        print(
            "Name a repository: `wonka work <owner>/<repository>`, or set "
            "[github] repositories or [github] org in the config file.",
            file=sys.stderr,
        )
        return 1
    workers = args.workers or ((os.cpu_count() or 1) if yolo else 1)
    if sandbox_image() is not None:
        sandbox.remove_leftover_containers()
    github = GitHub(github_account())
    # Issues with an open pull request go on at the limit, as they bring it
    # down; `--yolo` runs without one.
    in_review = _InReview(github, None if yolo else max_open_pull_requests())
    listed, failures = _labelled_issues(github, args.repository)
    if not any(issues for _, issues in listed) and not failures:
        where = f" in {listed[0][0]}" if len(listed) == 1 else ""
        print(f"No open issues labelled '{label()}'{where}.")
        return 0
    token = podman.set_workers(workers)
    yolo_run: _YoloRun | None = None
    try:
        with _prefixed_by_issue(workers):
            if yolo:
                failures, yolo_run = _take_every_pass(
                    github, args.repository, listed, in_review, workers
                )
            else:
                issues = _listed_issues(listed)
                failures += _take_each_issue(github, issues, in_review, workers)
    finally:
        podman.reset_workers(token)
    if yolo_run is not None:
        return _outcomes(yolo_run, failures, github)
    return 1 if failures else 0

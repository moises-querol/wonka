"""Plan and implement the labelled open issues of the selected repositories."""

from __future__ import annotations

import argparse
import logging
import re
import sys
from itertools import groupby, takewhile

from langchain_core.exceptions import ModelTimeoutError

from wonka import bot
from wonka.agent import StepLimitError
from wonka.apply.command import apply_held, plan_hash
from wonka.git import Comment, GitError, GitHub, IssueReference, LabelledIssue
from wonka.plan.command import plan_held, refusal
from wonka.settings import (
    github_account,
    label,
    max_open_pull_requests,
    organisation,
    prefix,
    repositories,
    require_approval,
    trust,
    workspace_root,
)
from wonka.work.commands import take_commands
from wonka.work.status import Situation, last_failure, publish
from wonka.workspace import IssueLog, IssueWorkspace, Log, deciding_runs, new_log

_SLUG = re.compile(r"(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+)")
# Failures that concern one issue, so the next issue may still succeed. Others,
# such as a rejected API key, would fail every issue and stop the command.
_ISSUE_FAILURES = (GitError, OSError, ValueError, StepLimitError, ModelTimeoutError)
# Runs in a row that end unfinished before `work` stops retrying the issue.
_UNFINISHED_RUN_LIMIT = 2
logger = logging.getLogger(__name__)


def _parse_slug(text: str) -> str:
    match = _SLUG.fullmatch(text.strip())
    if not match or {match["owner"], match["repository"]} & {".", ".."}:
        raise ValueError(f"Not a repository: {text}. Expected <owner>/<repository>.")
    return f"{match['owner']}/{match['repository']}"


def _attention_reason(log: Log, plan: str) -> str | None:
    """Say why the issue waits for a person, or return None when `work` may
    try again.

    Another run with the same plan would most likely end the same way after
    a run that used all its rounds, or after several that ended unfinished.
    An edited plan, a `wonka apply` call made by hand, or `/wonka apply` since
    the last run lets `work` try again.
    """
    if not log["runs"] or log.get("retry_after_run") == len(log["runs"]):
        return None
    # A run that only updated the branch did not try the work again.
    runs = deciding_runs(log["runs"])
    if not runs:
        return None
    unfinished = sum(
        1 for _ in takewhile(lambda r: r["outcome"] != "published", reversed(runs))
    )
    if runs[-1]["outcome"] == "failed":
        reason = "The last run failed"
    elif unfinished >= _UNFINISHED_RUN_LIMIT:
        reason = f"The last {unfinished} runs ended unfinished"
    else:
        return None
    return reason if log.get("plan_sha256") == plan_hash(plan) else None


def _open_log(
    github: GitHub, reference: IssueReference, workspace: IssueWorkspace
) -> IssueLog:
    """Return the issue's log, starting one the first time `work` takes it."""
    if workspace.read_log() is None:
        issue = github.issue_details(reference)
        workspace.write_log(
            new_log(
                reference.slug,
                {
                    "url": reference.url,
                    "number": reference.number,
                    "title": issue.title,
                },
            )
        )
    return IssueLog.load(workspace)


def _next_step(
    reference: IssueReference, workspace: IssueWorkspace, log: IssueLog
) -> tuple[Situation, int]:
    """Take the issue's next step: plan it if needed, then implement.

    With `[github]` `require_approval`, a plan is implemented only once its
    hash is the one `/wonka apply` approved, or the one a run implemented.
    `/wonka cancel` holds the issue until `/wonka apply` or `/wonka plan`.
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
            f"The issue was refused: {reason} Edit {workspace.plan} to plan it anyway."
        )
        return "refused", 0
    digest = plan_hash(plan)
    approved = (log.data.get("approved_plan_sha256"), log.data.get("plan_sha256"))
    if require_approval() and digest not in approved:
        print(f"Waiting for `/wonka apply` on the plan {workspace.plan}.")
        return "approval", 0
    attention = _attention_reason(log.data, plan)
    if attention is not None:
        print(
            f"{attention} and the plan is unchanged. Edit {workspace.plan}, run "
            "`wonka apply` on it, or comment `/wonka apply` to try again."
        )
        return "attention", 0
    log.set(approved_plan_sha256=digest)
    code = apply_held(workspace.plan)
    log.reload()
    if log.data["runs"] and log.data["runs"][-1]["outcome"] == "cancelled":
        return "cancelled", code
    return ("attention" if _attention_reason(log.data, plan) else "working"), code


def _plan_text(workspace: IssueWorkspace) -> str | None:
    path = workspace.plan
    return path.read_text(encoding="utf-8") if path.is_file() else None


def commands_step(github: GitHub, reference: IssueReference) -> int:
    """Acknowledge queued commands and update status without starting a step."""
    return _work_on(github, reference, commands_only=True)


def _work_on(
    github: GitHub, reference: IssueReference, *, commands_only: bool = False
) -> int:
    """Act on the issue's commands, take its next step, and show its status."""
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    with workspace.lock():
        log = _open_log(github, reference, workspace)

        def replan(guidance: Comment | None) -> None:
            plan_held(reference, guidance)

        take_commands(github, reference, workspace, log, trust(), replan)
        try:
            if commands_only:
                situation: Situation = (
                    "cancelled" if log.data.get("cancelled") else "working"
                )
                code = 0
            else:
                situation, code = _next_step(reference, workspace, log)
            if situation == "cancelled":
                # Act on the cancel that ended the run, so the hold starts now.
                take_commands(github, reference, workspace, log, trust(), replan)
                if not log.data.get("cancelled"):
                    situation = "working"
        except _ISSUE_FAILURES as error:
            log.reload()
            failure = str(error) or type(error).__name__
            publish(github, reference, log, _plan_text(workspace), "error", failure)
            raise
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
    """Take the label off an issue whose bots were stopped, and say so once.

    The stop stays recorded in the log whether or not the label comes off.
    """
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    with workspace.lock():
        log = workspace.read_log()
        if log is None or log.get("bot_stop") != "stopped":
            return
        try:
            github.remove_label(reference.slug, reference.number, label())
            removed = f"the label `{label()}` was taken off #{reference.number}"
        except GitError as error:
            print(
                f"Could not remove the label '{label()}' from the issue: {error}",
                file=sys.stderr,
            )
            removed = f"the label `{label()}` could not be taken off"
        recorded = log.get("pull_request")
        if recorded:
            text = (
                f"Wonka stopped answering comments from bots: {log.get('bot_runs', 0)} "
                "runs in a row were started only by them, as many as `[github]` "
                f"`max_bot_runs` allows, and {removed}. To continue, make sure "
                "the issue has the label and comment with what to do, or change "
                "the plan."
            )
            github.add_comment(
                reference.slug,
                recorded["number"],
                f"{bot.sign(text, github.account.name())}\n\n{bot.REPLY_MARKER}",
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


def _issues_in_review(github: GitHub, slug: str) -> set[int]:
    """Return the numbers of the issues whose branch has an open pull request."""
    branch = re.compile(rf"{re.escape(prefix())}(\d+)-")
    return {
        int(match[1])
        for pull_request in github.pull_requests(slug)
        if (match := branch.match(pull_request.branch))
    }


def _has_open_pull_request(reference: IssueReference) -> bool:
    """Whether the issue's last call left it with an open pull request."""
    log = IssueWorkspace.for_issue(workspace_root(), reference).read_log()
    return bool(log and log.get("pull_request") and log.get("status") == "pr_open")


def _display_blocker(blocker: IssueReference, slug: str) -> str:
    return f"#{blocker.number}" if blocker.slug == slug else blocker.url


def _take(
    github: GitHub, issue: LabelledIssue, limit: int | None, in_review: set[int]
) -> bool:
    """Take one issue's next step unless it waits; return whether it failed.

    `in_review` holds the issues whose pull request is open; an issue that
    opens one joins it.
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
        if limit and reference.number not in in_review and len(in_review) >= limit:
            print(
                f"Waiting: {len(in_review)} of Wonka's pull requests are open, "
                "as many as [github] max_open_pull_requests allows."
            )
            return False
        failed = _work_on(github, reference) != 0
        _announce_bot_stop(github, reference)
        if limit and _has_open_pull_request(reference):
            in_review.add(reference.number)
        return failed
    except _ISSUE_FAILURES as error:
        print(str(error) or type(error).__name__, file=sys.stderr)
        return True


def step(github: GitHub, reference: IssueReference) -> bool:
    """Take one issue's next step as `work` does; return whether it failed.

    Its blockers are always looked up, since no listing counted them.
    """
    limit = max_open_pull_requests()
    in_review = _issues_in_review(github, reference.slug) if limit else set()
    return _take(github, LabelledIssue(reference, total_blocked_by=1), limit, in_review)


def issues_in_review(github: GitHub, slug: str) -> list[IssueReference]:
    """Return the labelled issues of a repository whose pull request is open."""
    in_review = _issues_in_review(github, slug)
    return [
        issue.reference
        for issue in github.labelled_issues(slug, label())
        if issue.reference.number in in_review
    ]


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
    slugs = [_parse_slug(argument)] if argument else list(repositories())
    listed: list[tuple[str, list[LabelledIssue]]] = []
    failures = 0
    for slug in slugs:
        try:
            listed.append((slug, list(github.labelled_issues(slug, label()))))
        except _ISSUE_FAILURES as error:
            print(f"{slug}: {error or type(error).__name__}", file=sys.stderr)
            failures += 1
    return listed, failures


def _work_on_repository(github: GitHub, slug: str, issues: list[LabelledIssue]) -> int:
    """Give each of a repository's issues its next step; return the failures."""
    limit = max_open_pull_requests()
    # Issues with an open pull request go on at the limit, as they bring it down.
    in_review = _issues_in_review(github, slug) if limit else set()
    return sum(_take(github, issue, limit, in_review) for issue in issues)


def run(args: argparse.Namespace) -> int:
    if not (args.repository or repositories() or organisation()):
        print(
            "Name a repository: `wonka work <owner>/<repository>`, or set "
            "[github] repositories or [github] org in the config file.",
            file=sys.stderr,
        )
        return 1
    github = GitHub(github_account())
    listed, failures = _labelled_issues(github, args.repository)
    found = [(slug, issues) for slug, issues in listed if issues]
    if not found and not failures:
        where = f" in {listed[0][0]}" if len(listed) == 1 else ""
        print(f"No open issues labelled '{label()}'{where}.")
        return 0
    for slug, issues in found:
        try:
            failures += _work_on_repository(github, slug, issues)
        except _ISSUE_FAILURES as error:
            print(f"{slug}: {error or type(error).__name__}", file=sys.stderr)
            failures += 1
    return 1 if failures else 0

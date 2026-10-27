"""Plan and implement every open issue of a repository that carries the label."""

from __future__ import annotations

import argparse
import logging
import re
import sys
from itertools import takewhile

from langchain_core.exceptions import ModelTimeoutError

from wonka import bot
from wonka.agent import StepLimitError
from wonka.git import GitError, GitHub, IssueReference, LabelledIssue
from wonka.implement.command import implement_plan, plan_hash
from wonka.plan.command import plan_issue, refusal
from wonka.settings import (
    github_account,
    label,
    max_open_pull_requests,
    prefix,
    workspace_root,
)
from wonka.workspace import IssueWorkspace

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


def _attention_reason(workspace: IssueWorkspace) -> str | None:
    """Say why the issue waits for an edited plan or an `implement` call made
    by hand, or return None when `work` may try again.

    Another run with the same plan would most likely end the same way after
    a run that used all its rounds, or after several that ended unfinished.
    """
    log = workspace.read_log()
    if log is None or not log["runs"]:
        return None
    runs = reversed(log["runs"])
    unfinished = sum(1 for _ in takewhile(lambda r: r["outcome"] != "published", runs))
    if log["runs"][-1]["outcome"] == "failed":
        reason = "The last run failed"
    elif unfinished >= _UNFINISHED_RUN_LIMIT:
        reason = f"The last {unfinished} runs ended unfinished"
    else:
        return None
    plan = workspace.plan.read_text(encoding="utf-8")
    return reason if log.get("plan_sha256") == plan_hash(plan) else None


def _work_on(reference: IssueReference) -> int:
    """Take the issue's next step: plan it first if needed, then implement."""
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    if not workspace.plan.is_file():
        logger.debug("issue #%d: no plan yet", reference.number)
        plan_issue(reference)
    reason = refusal(workspace.plan.read_text(encoding="utf-8"))
    if reason is not None:
        print(
            f"The issue was refused: {reason} Edit {workspace.plan} to plan it anyway."
        )
        return 0
    attention = _attention_reason(workspace)
    if attention is not None:
        print(
            f"{attention} and the plan is unchanged. Edit "
            f"{workspace.plan} or run `wonka implement` on it to try again."
        )
        return 0
    return implement_plan(workspace.plan)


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


def run(args: argparse.Namespace) -> int:
    slug = _parse_slug(args.repository)
    github = GitHub(github_account())
    issues = github.labelled_issues(slug, label())
    if not issues:
        print(f"No open issues labelled '{label()}' in {slug}.")
        return 0
    limit = max_open_pull_requests()
    # Issues with an open pull request go on at the limit, as they bring it down.
    in_review = _issues_in_review(github, slug) if limit else set()
    failures = 0
    for issue in issues:
        reference = issue.reference
        print(f"Issue {reference.url}", flush=True)
        try:
            blockers = _open_blockers(github, issue)
            if blockers:
                displayed = [
                    _display_blocker(blocker, reference.slug) for blocker in blockers
                ]
                print(f"Issue is blocked by: {', '.join(displayed)}")
                continue
            if limit and reference.number not in in_review and len(in_review) >= limit:
                print(
                    f"Waiting: {len(in_review)} of Wonka's pull requests are open, "
                    "as many as [github] max_open_pull_requests allows."
                )
                continue
            failures += _work_on(reference) != 0
            _announce_bot_stop(github, reference)
            if limit and _has_open_pull_request(reference):
                in_review.add(reference.number)
        except _ISSUE_FAILURES as error:
            print(str(error) or type(error).__name__, file=sys.stderr)
            failures += 1
    return 1 if failures else 0

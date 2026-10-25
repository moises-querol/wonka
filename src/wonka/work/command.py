"""Plan and implement every open issue of a repository that carries the label."""

from __future__ import annotations

import argparse
import logging
import re
import sys

from langchain_core.exceptions import ModelTimeoutError

from wonka.agent import StepLimitError
from wonka.git import GitError, GitHub, IssueReference, LabelledIssue
from wonka.implement.command import implement_plan, plan_hash
from wonka.plan.command import plan_issue, refusal
from wonka.settings import github_account, label, workspace_root
from wonka.workspace import IssueWorkspace

_SLUG = re.compile(r"(?P<owner>[\w.-]+)/(?P<repository>[\w.-]+)")
# Failures that concern one issue, so the next issue may still succeed. Others,
# such as a rejected API key, would fail every issue and stop the command.
_ISSUE_FAILURES = (GitError, OSError, ValueError, StepLimitError, ModelTimeoutError)
logger = logging.getLogger(__name__)


def _parse_slug(text: str) -> str:
    match = _SLUG.fullmatch(text.strip())
    if not match or {match["owner"], match["repository"]} & {".", ".."}:
        raise ValueError(f"Not a repository: {text}. Expected <owner>/<repository>.")
    return f"{match['owner']}/{match['repository']}"


def _needs_attention(workspace: IssueWorkspace) -> bool:
    """Whether the last run used all its rounds and the plan is unchanged since.

    Trying again would most likely fail the same way, so the issue waits for
    an edited plan or an `implement` call made by hand.
    """
    log = workspace.read_log()
    if log is None or not log["runs"] or log["runs"][-1]["outcome"] != "failed":
        return False
    plan = workspace.plan.read_text(encoding="utf-8")
    return log.get("plan_sha256") == plan_hash(plan)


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
    if _needs_attention(workspace):
        print(
            "The last run failed and the plan is unchanged. Edit "
            f"{workspace.plan} or run `wonka implement` on it to try again."
        )
        return 0
    return implement_plan(workspace.plan)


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


def _display_blocker(blocker: IssueReference, slug: str) -> str:
    return f"#{blocker.number}" if blocker.slug == slug else blocker.url


def run(args: argparse.Namespace) -> int:
    slug = _parse_slug(args.repository)
    github = GitHub(github_account())
    issues = github.labelled_issues(slug, label())
    if not issues:
        print(f"No open issues labelled '{label()}' in {slug}.")
        return 0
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
            failures += _work_on(reference) != 0
        except _ISSUE_FAILURES as error:
            print(str(error) or type(error).__name__, file=sys.stderr)
            failures += 1
    return 1 if failures else 0

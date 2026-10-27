"""Turn a GitHub issue into an implementation plan."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import cast

from wonka import prompts
from wonka.agent import AgentProgress, run_agent
from wonka.bot import REPLY_MARKER
from wonka.git import Account, GitHub, Issue, IssueReference, Repository, Trust
from wonka.guidelines import guidelines_section
from wonka.lessons import Lessons
from wonka.models import ModelFactory, ModelSettings
from wonka.settings import (
    base_branch,
    command_timeout,
    github_account,
    model_settings,
    trust,
    workspace_root,
)
from wonka.tools import reading_tools
from wonka.workspace import LOG_VERSION, IssueDetails, IssueWorkspace, Log, Planning

logger = logging.getLogger(__name__)
# The first line of a plan that refuses its issue instead of planning it.
REFUSED = "## Refused"


def _issue_text(issue: Issue, guidelines: str, lessons: Lessons, trusted: Trust) -> str:
    """Render the issue, its trusted comments, the guidelines, and the lessons.

    Wonka's own comments are left out, whoever posted them.
    """
    pieces = [
        f"Issue: {issue.reference.url}",
        prompts.fence("issue_title", issue.title),
        prompts.fence("issue_body", issue.body),
    ]
    pieces.extend(
        prompts.fence("comment", comment.body, author=comment.author)
        for comment in issue.comments
        if trusted.trusts(comment) and REPLY_MARKER not in comment.body
    )
    pieces.append(guidelines)
    pieces.append(lessons.section("implement", "review"))
    return "\n\n".join(piece for piece in pieces if piece)


def refusal(plan: str) -> str | None:
    """Return why the planning agent refused the issue, or None for a plan."""
    heading, _, reason = plan.strip().partition("\n")
    if heading.strip().lower() != REFUSED.lower():
        return None
    return reason.strip() or "The planning agent gave no reason."


def _prepare_repository(
    workspace: IssueWorkspace, reference: IssueReference, account: Account
) -> Repository:
    """Return the issue's clone on the up-to-date base branch.

    A clone already on the issue's branch holds work in progress, so it is used
    as it is.
    """
    repository = Repository.open_or_clone(
        reference.clone_url,
        workspace.repository,
        command_timeout(),
        credentials=lambda: account.environment(reference.slug),
        base=base_branch(),
    )
    repository.fetch()
    repository.require_base()
    branch = repository.current_branch()
    if branch in (repository.default_branch(), repository.base_branch()):
        repository.switch_to_base()
    return repository


def _save_log(
    workspace: IssueWorkspace, issue: Issue, model: ModelSettings
) -> tuple[Log, Planning, bool]:
    """Start one planning entry and say whether this created the issue's log."""
    details: IssueDetails = {
        "url": issue.reference.url,
        "number": issue.reference.number,
        "title": issue.title,
    }
    log = workspace.read_log()
    created = log is None
    if log is None:
        log = cast(
            Log,
            {
                "version": LOG_VERSION,
                "repository": issue.reference.slug,
                "issue": details,
                "branch": None,
                "status": "failed",
                "runs": [],
            },
        )
    log["issue"] = details
    entry: Planning = {"model": model.label, "usage": {}}
    log["planning"] = [*log.get("planning", []), entry]
    workspace.write_log(log)
    return log, entry, created


def plan_issue(reference: IssueReference) -> Path:
    """Write the issue's plan into its folder and return the plan's path."""
    account = github_account()
    issue = GitHub(account).issue(reference)
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    logger.info(
        "issue #%d %r with %d comments; workspace %s",
        reference.number,
        issue.title,
        len(issue.comments),
        workspace.root,
    )
    with workspace.lock():
        repository = _prepare_repository(workspace, reference, account)
        model = model_settings(["plan"])["plan"]
        log, entry, created = _save_log(workspace, issue, model)

        def save_progress(progress: AgentProgress) -> None:
            entry["usage"] = progress.usage
            workspace.write_log(log)

        plan = run_agent(
            name="planning",
            model=ModelFactory.create(model),
            system_prompt=prompts.load("plan.md"),
            tools=reading_tools(repository.path),
            request=_issue_text(
                issue,
                guidelines_section(repository),
                Lessons(workspace.lessons),
                trust(),
            ),
            max_steps=model.max_agent_steps,
            on_progress=save_progress,
        )
        if not plan.strip():
            raise ValueError("The model returned an empty plan.")
        workspace.plan.write_text(plan, encoding="utf-8")
        logger.debug("plan: wrote %d characters to %s", len(plan), workspace.plan)
        if created:
            log["status"] = "planned"
            workspace.write_log(log)
    return workspace.plan


def run(args: argparse.Namespace) -> int:
    path = plan_issue(IssueReference.parse(args.issue))
    print(path)
    reason = refusal(path.read_text(encoding="utf-8"))
    if reason is None:
        return 0
    print(f"The issue was refused: {reason}", file=sys.stderr)
    return 1

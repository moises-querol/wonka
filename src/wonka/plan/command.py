"""Turn a GitHub issue into an implementation plan."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from wonka import prompts
from wonka.agent import AgentProgress, run_agent
from wonka.bot import REPLY_MARKER, is_command
from wonka.git import (
    Account,
    Comment,
    GitHub,
    Issue,
    IssueReference,
    Repository,
    Trust,
)
from wonka.guidelines import guidelines_section
from wonka.lessons import Lessons
from wonka.models import ModelFactory, ModelSettings
from wonka.settings import (
    base_branch,
    command_timeout,
    github_account,
    github_host,
    model_settings,
    trust,
    workspace_root,
)
from wonka.tools import reading_tools
from wonka.workspace import (
    IssueDetails,
    IssueWorkspace,
    Log,
    Planning,
    new_log,
    record_times,
)

logger = logging.getLogger(__name__)
# The first line of a plan that refuses its issue instead of planning it.
REFUSED = "## Refused"


def _issue_text(
    issue: Issue,
    guidelines: str,
    lessons: Lessons,
    trusted: Trust,
    guidance: Comment | None = None,
) -> str:
    """Render the issue, its trusted comments, the guidelines, and the lessons.

    Wonka's own comments and `/wonka` commands are left out, whoever posted
    them; the guidance of a `/wonka plan` command comes last.
    """
    pieces = [
        f"Issue: {issue.reference.url}",
        prompts.fence("issue_title", issue.title),
        prompts.fence("issue_body", issue.body),
    ]
    pieces.extend(
        prompts.fence("comment", comment.body, author=comment.author)
        for comment in issue.comments
        if trusted.trusts(comment)
        and REPLY_MARKER not in comment.body
        and not is_command(comment.body)
    )
    if guidance is not None:
        pieces.append(
            "Guidance for this plan, from a person who may approve it:\n"
            + prompts.fence("comment", guidance.body, author=guidance.author)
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
    """Start one planning entry and say whether the issue had no run yet."""
    details: IssueDetails = {
        "url": issue.reference.url,
        "number": issue.reference.number,
        "title": issue.title,
    }
    log = workspace.read_log() or new_log(issue.reference.slug, details)
    unplanned = not log["runs"]
    if log.get("status") == "new":
        # Until the plan is written, a failed planning is what the log shows.
        log["status"] = "failed"
    log["issue"] = details
    entry: Planning = {"model": model.label, "usage": {}}
    log["planning"] = [*log.get("planning", []), entry]
    workspace.write_log(log)
    return log, entry, unplanned


def plan_issue(reference: IssueReference, guidance: Comment | None = None) -> Path:
    """Write the issue's plan into its folder and return the plan's path.

    `guidance` is a person's `/wonka plan` comment for the planning agent.
    """
    account = github_account()
    issue = GitHub(account).issue(reference)
    with IssueWorkspace.for_issue(workspace_root(), reference).lock():
        return _write_plan(reference, issue, account, guidance)


def plan_held(reference: IssueReference, guidance: Comment | None = None) -> Path:
    """Plan the issue as `plan_issue` does, for a caller that holds its lock."""
    account = github_account()
    return _write_plan(reference, GitHub(account).issue(reference), account, guidance)


def _write_plan(
    reference: IssueReference,
    issue: Issue,
    account: Account,
    guidance: Comment | None,
) -> Path:
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    logger.info(
        "issue #%d %r with %d comments; workspace %s",
        reference.number,
        issue.title,
        len(issue.comments),
        workspace.root,
    )
    repository = _prepare_repository(workspace, reference, account)
    model = model_settings(["plan"])["plan"]
    log, entry, unplanned = _save_log(workspace, issue, model)

    def save_progress(progress: AgentProgress) -> None:
        entry["usage"] = progress.usage
        workspace.write_log(log)

    with record_times(entry, lambda: workspace.write_log(log)):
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
                guidance,
            ),
            max_steps=model.max_agent_steps,
            on_progress=save_progress,
        )
    if not plan.strip():
        raise ValueError("The model returned an empty plan.")
    workspace.plan.write_text(plan, encoding="utf-8")
    logger.debug("plan: wrote %d characters to %s", len(plan), workspace.plan)
    if unplanned:
        log["status"] = "planned"
        workspace.write_log(log)
    return workspace.plan


def run(args: argparse.Namespace) -> int:
    path = plan_issue(IssueReference.parse(args.issue, github_host()))
    print(path)
    reason = refusal(path.read_text(encoding="utf-8"))
    if reason is None:
        return 0
    print(f"The issue was refused: {reason}", file=sys.stderr)
    return 1

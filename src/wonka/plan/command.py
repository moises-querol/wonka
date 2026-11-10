"""Turn a GitHub issue into an implementation plan."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from wonka import prompts, toolchain
from wonka.agent import AgentProgress, run_agent
from wonka.bot import REPLY_MARKER, is_command
from wonka.git import (
    Account,
    Comment,
    GitError,
    GitHub,
    Issue,
    IssueReference,
    Repository,
    RepositoryReference,
    Trust,
)
from wonka.guidelines import guidelines_section
from wonka.lessons import Lessons
from wonka.models import ModelFactory, ModelSettings
from wonka.plan.sections import missing_sections, refusal
from wonka.settings import (
    agent_timeout,
    base_branch,
    command_timeout,
    github_account,
    github_host,
    model_settings,
    trust,
    workspace_root,
)
from wonka.targets import code_repository
from wonka.tools import reading_tools
from wonka.workspace import (
    IssueDetails,
    IssueWorkspace,
    Log,
    Planning,
    deciding_runs,
    new_log,
    record_times,
)

logger = logging.getLogger(__name__)
# A plan is a few thousand characters; an answer far longer is a model that
# ran on, such as one repeating a tool call it wrote as text.
MAX_PLAN_CHARS = 50_000


def _issue_text(
    issue: Issue,
    slug: str,
    guidelines: str,
    lessons: Lessons,
    trusted: Trust,
    guidance: Comment | None,
    earlier: str,
) -> str:
    """Render the issue, its trusted comments, the guidelines, and the lessons.

    `slug` is the repository the issue changes. Wonka's own comments and
    `/wonka` commands are left out, whoever posted them; the guidance of a
    `/wonka plan` command follows them, and `earlier`, a plan that did not
    finish, comes last.
    """
    pieces = [f"Issue: {issue.reference.url}"]
    if slug != issue.reference.slug:
        pieces.append(
            f"The issue is implemented in the repository {slug}, which your tools read."
        )
    pieces += [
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
            "Guidance for this plan, from a person trusted to command Wonka:\n"
            + prompts.fence("comment", guidance.body, author=guidance.author)
        )
    pieces.append(guidelines)
    pieces.append(lessons.section("implement", "review"))
    pieces.append(earlier)
    return prompts.join(pieces)


def _earlier_attempt(workspace: IssueWorkspace, log: Log) -> str:
    """The plan whose last run did not finish, and why, for the next plan.

    Empty when the last run finished, or there is no plan yet.
    """
    runs = deciding_runs(log["runs"])
    if (
        not runs
        or runs[-1]["outcome"] in ("published", "cancelled")
        or not workspace.plan.is_file()
    ):
        return ""
    failure = runs[-1].get("failure") or runs[-1].get("error") or "No reason was kept."
    return prompts.join(
        [
            "An earlier plan of this issue was carried out and did not finish. "
            "Write a new plan that avoids what stopped it.",
            prompts.fence("plan", workspace.plan.read_text(encoding="utf-8")),
            "Why its last run stopped:\n" + prompts.fence("failure", failure),
        ]
    )


def _prepare_repository(
    workspace: IssueWorkspace, slug: str, account: Account
) -> Repository:
    """Return the clone of the repository `slug` on the up-to-date base branch.

    A clone already on the issue's branch holds work in progress, so it is used
    as it is.
    """
    repository = Repository.open_or_clone(
        RepositoryReference.from_slug(slug, account.host).clone_url,
        workspace.repository,
        command_timeout(),
        credentials=lambda: account.environment(slug),
        base=base_branch(),
    )
    repository.fetch()
    repository.require_base()
    branch = repository.current_branch()
    if branch in (repository.default_branch(), repository.base_branch()):
        repository.switch_to_base()
    return repository


def _save_log(
    workspace: IssueWorkspace, issue: Issue, slug: str, model: ModelSettings
) -> tuple[Log, Planning, bool]:
    """Start one planning entry and say whether the issue had no run yet."""
    details: IssueDetails = {
        "url": issue.reference.url,
        "number": issue.reference.number,
        "title": issue.title,
    }
    log = workspace.read_log() or new_log(slug, details)
    unplanned = not log["runs"]
    if log.get("status") == "new":
        # Until the plan is written, a failed planning is what the log shows.
        log["status"] = "failed"
    log["issue"] = details
    entry: Planning = {
        "model": model.label,
        "settings": model.logged,
        "max_steps": model.max_agent_steps,
        "tool_calls": [],
        "usage": {},
    }
    log["planning"] = [*log.get("planning", []), entry]
    workspace.write_log(log)
    return log, entry, unplanned


def plan_issue(reference: IssueReference) -> Path:
    """Write the issue's plan into its folder and return the plan's path.

    The issue is read first, so a wrong URL leaves no folder behind.
    """
    account = github_account()
    github = GitHub(account)
    issue = github.issue(reference)
    with IssueWorkspace.for_issue(workspace_root(), reference).lock():
        return _write_plan(reference, issue, github, None)


def plan_held(reference: IssueReference, guidance: Comment | None = None) -> Path:
    """Plan the issue as `plan_issue` does, for a caller that holds its lock.

    `guidance` is a person's `/wonka plan` comment for the planning agent.
    """
    github = GitHub(github_account())
    return _write_plan(reference, github.issue(reference), github, guidance)


def _warn_uncovered(
    github: GitHub, slug: str, toolchains: Sequence[toolchain.Toolchain]
) -> None:
    """Warn about a language of the repository that none of its toolchains runs.

    The warning never stops the plan: GitHub's count may name code, such as
    scripts, that needs no toolchain.
    """
    try:
        languages = github.languages(slug)
    except GitError as error:
        logger.debug("languages: GitHub's count is unreadable: %s", error)
        return
    missing = toolchain.uncovered(languages, {item.name for item in toolchains})
    if missing:
        logger.warning("%s", toolchain.uncovered_warning(slug, missing))


def _write_plan(
    reference: IssueReference,
    issue: Issue,
    github: GitHub,
    guidance: Comment | None,
) -> Path:
    account = github.account
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    logger.info(
        "issue #%d %r with %d comments; workspace %s",
        reference.number,
        issue.title,
        len(issue.comments),
        workspace.root,
    )
    # The repository is chosen once; a log already records it.
    recorded = workspace.read_log()
    slug = recorded["repository"] if recorded else code_repository(issue)
    repository = _prepare_repository(workspace, slug, account)
    # An unrecognized repository, or a Go one with no sandbox, stops here,
    # before the planning model is called.
    toolchains = toolchain.resolve(repository.path, slug)
    _warn_uncovered(github, slug, toolchains)
    model = model_settings(["plan"])["plan"]
    log, entry, unplanned = _save_log(workspace, issue, slug, model)

    def save_progress(progress: AgentProgress) -> None:
        entry["tool_calls"] = progress.tool_calls
        entry["usage"] = progress.usage
        if progress.limit:
            entry["limit"] = progress.limit
        if progress.requests:
            entry["requests"] = progress.requests
        if progress.retries:
            entry["retries"] = progress.retries
        workspace.write_log(log)

    with record_times(entry, lambda: workspace.write_log(log)):
        plan = run_agent(
            name="planning",
            model=ModelFactory.create(model),
            system_prompt=prompts.load("plan.md"),
            tools=reading_tools(repository.path),
            request=_issue_text(
                issue,
                slug,
                guidelines_section(repository),
                Lessons(workspace.lessons(slug)),
                trust(),
                guidance,
                _earlier_attempt(workspace, log),
            ),
            max_steps=model.max_agent_steps,
            max_seconds=agent_timeout(),
            on_progress=save_progress,
        )
    if not plan.strip():
        raise ValueError("The model returned an empty plan.")
    if len(plan) > MAX_PLAN_CHARS:
        raise ValueError(
            f"The model returned {len(plan):,} characters, more than a plan "
            f"has ({MAX_PLAN_CHARS:,} at most), so they were not kept. It "
            f"begins: {plan[:200]!r}"
        )
    if missing := missing_sections(plan):
        raise ValueError(
            f"The model returned a plan with nothing under {' or '.join(missing)}, "
            f"so it was not kept. It begins: {plan[:200]!r}"
        )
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

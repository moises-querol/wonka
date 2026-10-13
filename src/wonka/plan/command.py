"""Turn a GitHub issue into an implementation plan."""

from __future__ import annotations

import argparse

from wonka import prompts
from wonka.agent import run_agent
from wonka.git import GitHub, Issue, IssueReference, Repository
from wonka.settings import command_timeout, create_model, max_iterations, workspace_root
from wonka.tools import reading_tools
from wonka.workspace import LOG_VERSION, IssueWorkspace


def _issue_text(issue: Issue) -> str:
    """Render the issue and the comments of people with a role in the repository."""
    pieces = [
        f"Issue: {issue.reference.url}",
        f"Title: {issue.title}",
        f"Description:\n{issue.body}",
    ]
    for comment in issue.comments:
        if comment.trusted:
            pieces.append(f"Comment by {comment.author}:\n{comment.body}")
    return "\n\n".join(pieces)


def _prepare_repository(
    workspace: IssueWorkspace, reference: IssueReference
) -> Repository:
    """Clone the issue's repository, or refresh a clone still on the default branch.

    A clone already on the issue's branch holds work in progress, so it is used
    as it is.
    """
    repository = Repository(workspace.repository, command_timeout())
    if not repository.exists():
        return Repository.clone(
            reference.clone_url, workspace.repository, command_timeout()
        )
    if repository.current_branch() == repository.default_branch():
        repository.pull()
    return repository


def run(args: argparse.Namespace) -> int:
    reference = IssueReference.parse(args.issue)
    issue = GitHub().issue(reference)
    workspace = IssueWorkspace.for_issue(workspace_root(), reference)
    with workspace.lock():
        repository = _prepare_repository(workspace, reference)
        usage: dict[str, object] = {}
        plan = run_agent(
            model=create_model(),
            system_prompt=prompts.load("plan.md"),
            tools=reading_tools(repository.path),
            request=_issue_text(issue),
            max_iterations=max_iterations(),
            on_progress=lambda progress: usage.update(progress.usage),
        )
        if not plan.strip():
            raise ValueError("The model returned an empty plan.")
        workspace.plan.write_text(plan, encoding="utf-8")
        log = workspace.read_log() or {
            "version": LOG_VERSION,
            "repository": reference.slug,
            "branch": None,
            "status": "planned",
            "runs": [],
        }
        log["issue"] = {
            "url": reference.url,
            "number": reference.number,
            "title": issue.title,
        }
        log["planning"] = {"usage": usage}
        workspace.write_log(log)
    print(workspace.plan)
    return 0

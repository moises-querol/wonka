"""Implement a plan on the issue's branch and open its pull request."""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_core.language_models import BaseChatModel

from wonka import prompts
from wonka.agent import AgentProgress, run_agent
from wonka.environment import install_dependencies
from wonka.git import Comment, GitHub, IssueReference, Repository
from wonka.implement.comments import checked, new_comments, triage
from wonka.implement.publish import publish
from wonka.implement.requests import audit_log, implementation_request
from wonka.implement.review import review
from wonka.settings import (
    command_timeout,
    create_model,
    create_review_model,
    max_iterations,
    max_rounds,
)
from wonka.tools import repository_tools, run_pytest
from wonka.workspace import IssueLog, IssueWorkspace

OUTPUT_TAIL_CHARS = 4000
_MAX_BRANCH_SLUG_CHARS = 50


def branch_name(number: int, title: str) -> str:
    """Name the issue's branch after its number and title."""
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    slug = slug[:_MAX_BRANCH_SLUG_CHARS].strip("-")
    return f"{number}-{slug or 'issue'}"


def _prepare_branch(repository: Repository, log: IssueLog) -> str:
    """Switch to the issue's up-to-date branch, creating it when it is new.

    A branch that already exists, here or on the remote, is reused and pulled,
    even when the issue was renamed since. The branch is then rebased onto the
    default branch.
    """
    issue = log.data["issue"]
    repository.fetch()
    prefix = f"{issue['number']}-"
    branch = log.data.get("branch") or next(
        (name for name in repository.branches() if name.startswith(prefix)), None
    )
    if branch and repository.branch_exists(branch):
        repository.pull(branch)
    else:
        branch = branch or branch_name(issue["number"], issue["title"])
        default = repository.default_branch()
        if repository.current_branch() != default:
            repository.checkout(default)
        repository.pull()
        repository.create_branch(branch)
    repository.rebase_onto_default()
    return branch


def _trigger(
    log: IssueLog, plan_hash: str, comments: Sequence[Comment], has_changes: bool
) -> str | None:
    """Decide why this call has work to do, or return None when it has none."""
    if not log.data.get("runs"):
        return "plan"
    if log.data.get("plan_sha256") != plan_hash:
        return "plan_updated"
    if log.data.get("status") != "pr_open" or has_changes:
        return "resume"
    return "pr_comments" if comments else None


def _run_tests(repository: Path) -> dict[str, object]:
    try:
        result = run_pytest(repository, command_timeout())
    except subprocess.TimeoutExpired:
        return {
            "exit_code": None,
            "output_tail": (
                f"pytest did not finish within {command_timeout()} seconds."
            ),
        }
    output = f"{result.stdout}{result.stderr}"
    return {
        "exit_code": result.returncode,
        "output_tail": output[-OUTPUT_TAIL_CHARS:] if result.returncode else "",
    }


def _record(log: IssueLog, entry: dict[str, object], progress: AgentProgress) -> None:
    entry["tool_calls"] = progress.tool_calls
    entry["usage"] = progress.usage
    log.save()


def _run_rounds(
    *,
    model: BaseChatModel,
    review_model: BaseChatModel,
    repository: Repository,
    workspace: IssueWorkspace,
    log: IssueLog,
    plan: str,
    trigger: str,
    comments: Sequence[Comment],
) -> str | None:
    """Implement, test, and review until everything passes or rounds run out.

    Every agent starts a new conversation and receives the audit log, so it
    knows what earlier rounds and runs did. Returns None on success, otherwise
    a description of what still fails.
    """
    base = f"origin/{repository.default_branch()}"
    reason = trigger
    failure = ""
    for _ in range(max_rounds()):
        request = implementation_request(
            reason=reason,
            plan=plan,
            comments=comments,
            changed_files=repository.changed_files(base),
            history=audit_log(log.data),
        )
        entry = log.begin_round(reason)
        try:
            entry["report"] = run_agent(
                model=model,
                system_prompt=prompts.load("implement.md"),
                tools=repository_tools(repository.path, command_timeout()),
                request=request,
                max_iterations=max_iterations(),
                on_progress=lambda progress, entry=entry: _record(log, entry, progress),
            )
        except ModelCallLimitExceededError:
            # The round's changes are kept; the tests decide what happens next.
            entry["report"] = (
                "The round ended at the model-decision limit before the agent "
                "wrote its report."
            )
        workspace.report.write_text(entry["report"], encoding="utf-8")

        log.set(status="testing")
        entry["tests"] = _run_tests(repository.path)
        if entry["tests"]["exit_code"] != 0:
            reason = "test_failures"
            failure = f"The tests still fail:\n{entry['tests']['output_tail']}"
            continue

        log.set(status="reviewing")
        entry["review"] = {
            "passed": False,
            "criteria": [],
            "tool_calls": [],
            "usage": {},
        }
        verdicts = review(
            model=review_model,
            repository=repository,
            plan=plan,
            history=audit_log(log.data),
            max_iterations=max_iterations(),
            on_progress=lambda progress, entry=entry: _record(
                log, entry["review"], progress
            ),
        )
        unmet = [verdict for verdict in verdicts if not verdict["met"]]
        entry["review"]["criteria"] = verdicts
        entry["review"]["passed"] = not unmet
        log.set(criteria=verdicts)
        if not unmet:
            return None
        reason = "review_failures"
        listing = "\n".join(f"- {verdict['criterion']}" for verdict in unmet)
        failure = f"Acceptance criteria are still unmet:\n{listing}"
    return failure


def _implement(workspace: IssueWorkspace, log: IssueLog, plan: str) -> int:
    issue = log.data["issue"]
    reference = IssueReference.parse(issue["url"])
    github = GitHub()
    repository = Repository(workspace.repository, command_timeout())
    if not repository.exists():
        repository = Repository.clone(
            reference.clone_url, workspace.repository, command_timeout()
        )
    branch = _prepare_branch(repository, log)
    log.set(branch=branch)
    install_dependencies(repository.path, command_timeout())

    pull_request = github.find_pull_request(reference.slug, branch)
    model = create_model()
    comments: list[Comment] = []
    skipped: list[Comment] = []
    triage_usage: dict[str, object] | None = None
    if pull_request:
        found = new_comments(
            github.pull_request_comments(reference.slug, pull_request.number),
            log.data.get("addressed_comments", []),
        )
        if found:
            comments, skipped, triage_usage = triage(model, found)
            # Comments that ask for nothing are checked off without a run.
            log.set(
                addressed_comments=[
                    *log.data.get("addressed_comments", []),
                    *(checked(comment, "skipped") for comment in skipped),
                ]
            )
    plan_hash = hashlib.sha256(plan.encode("utf-8")).hexdigest()
    trigger = _trigger(log, plan_hash, comments, repository.has_changes())
    if trigger is None:
        url = pull_request.url if pull_request else log.data["pull_request"]["url"]
        if skipped:
            print(f"Checked {len(skipped)} new comment(s); none asks for a change.")
        print(f"Nothing to do. Pull request: {url}")
        return 0

    run = log.begin_run(trigger)
    run["model_calls"] = (
        [{"purpose": "triage", "usage": triage_usage}]
        if triage_usage is not None
        else []
    )
    log.set(plan_sha256=plan_hash)
    try:
        failure = _run_rounds(
            model=model,
            review_model=create_review_model(),
            repository=repository,
            workspace=workspace,
            log=log,
            plan=plan,
            trigger=trigger,
            comments=comments,
        )
        if failure:
            log.finish_run("failed", status="failed")
            print(failure, file=sys.stderr)
            return 1
        log.set(status="publishing")
        pull_request = publish(
            model=model,
            github=github,
            repository=repository,
            slug=reference.slug,
            issue=issue,
            plan=plan,
            report=workspace.report.read_text(encoding="utf-8"),
            pull_request=pull_request,
            comments=comments,
            model_calls=run["model_calls"],
        )
    except BaseException as error:
        run["error"] = str(error) or type(error).__name__
        log.finish_run("error", status="failed")
        raise
    log.finish_run(
        "published",
        status="pr_open",
        head_commit=repository.head_commit(),
        pull_request={"number": pull_request.number, "url": pull_request.url},
        addressed_comments=[
            *log.data.get("addressed_comments", []),
            *(checked(comment, "addressed") for comment in comments),
        ],
    )
    print(pull_request.url)
    return 0


def run(args: argparse.Namespace) -> int:
    plan_path = Path(args.plan).resolve()
    plan = plan_path.read_text(encoding="utf-8")
    workspace = IssueWorkspace(plan_path.parent)
    log = IssueLog.load(workspace)
    with workspace.lock():
        return _implement(workspace, log, plan)

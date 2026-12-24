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
from wonka.issue_base import named_base, report_kept_base
from wonka.lessons import Lessons
from wonka.model_errors import explained
from wonka.models import ModelFactory
from wonka.plan.dependencies import instructions, requested
from wonka.plan.editor import edit_text
from wonka.plan.sections import (
    FOR_A_PERSON,
    carried_out,
    issue_hash,
    missing_sections,
    plan_repository,
    refusal,
    split_problems,
)
from wonka.providers import ModelSettings
from wonka.repository_settings import Loaded, configure, record, report
from wonka.settings import (
    agent_timeout,
    base_branch,
    code_repositories,
    command_timeout,
    github_account,
    github_host,
    issue_workspace,
    model_settings,
    repository_scope,
    trust,
    workspace_store,
)
from wonka.targets import candidate_repositories, new_issue_log
from wonka.tools import reading_tools
from wonka.workspace.audit import deciding_runs
from wonka.workspace.issue import IssueWorkspace, record_times
from wonka.workspace.log import Log, Planning
from wonka.workspace.usage import record_usage

logger = logging.getLogger(__name__)
# A plan is a few thousand characters; an answer far longer is a model that
# ran on, such as one repeating a tool call it wrote as text.
MAX_PLAN_CHARS = 50_000


def _issue_text(
    issue: Issue,
    slugs: Sequence[str],
    submodules: str,
    guidelines: str,
    lessons: str,
    trusted: Trust,
    guidance: Comment | None,
    earlier: str,
) -> str:
    """Render the issue, its trusted comments, the guidelines, and the lessons.

    `slugs` are the repositories the issue may change. Wonka's own comments
    and `/wonka` commands are left out, whoever posted them; the guidance of
    a `/wonka plan` command follows them, and `earlier`, a plan that did not
    finish, comes last.
    """
    pieces = [f"Issue: {issue.reference.url}"]
    if len(slugs) > 1:
        pieces.append(
            "The issue may change any of the repositories "
            f"{', '.join(slugs)}. Your tools read each one's clone under its "
            "`<owner>/<repo>/` path."
        )
    elif slugs[0] != issue.reference.slug:
        pieces.append(
            f"The issue is implemented in the repository {slugs[0]}, which your "
            "tools read."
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
    pieces.append(submodules)
    pieces.append(guidelines)
    pieces.append(lessons)
    pieces.append(earlier)
    return prompts.join(pieces)


def _earlier_attempt(workspace: IssueWorkspace, log: Log) -> str:
    """The plan whose last run did not finish, and why, for the next plan.

    Empty when the last run finished, or there is no plan yet.
    """
    runs = deciding_runs(log["runs"])
    if not runs or runs[-1]["outcome"] in ("published", "cancelled"):
        return ""
    plan = workspace.store.plan(workspace.issue)
    if plan is None:
        return ""
    failure = runs[-1].get("failure") or runs[-1].get("error") or "No reason was kept."
    return prompts.join(
        [
            "An earlier plan of this issue was carried out and did not finish. "
            "Write a new plan that avoids what stopped it.",
            prompts.fence("plan", plan),
            "Why its last run stopped:\n" + prompts.fence("failure", failure),
        ]
    )


def _prepare_repository(
    path: Path,
    slug: str,
    account: Account,
    base: str | None,
    issue: IssueReference,
    configured: bool = False,
) -> tuple[Repository, Loaded]:
    """Return the clone at `path` of the repository `slug` on its base branch.

    With `configured`, the `.wonka.yaml` of its fetched default branch applies
    to the rest of the call, and what was read of it is returned too. `base`,
    the `issue`'s own base branch, overrides both the file and the config. A
    clone already on the issue's branch holds work in progress, so it is used
    as it is.
    """
    repository = Repository.open_or_clone(
        RepositoryReference.from_slug(slug, account.host).clone_url,
        path,
        command_timeout(),
        credentials=lambda: account.environment(slug),
        base=base or base_branch(),
    )
    repository.fetch()
    loaded = configure(repository, slug) if configured else Loaded()
    if base:
        repository.base = base
    try:
        repository.require_base()
    except GitError as error:
        if not base:
            raise
        raise GitError(f"{issue.url}: its Base: line names {base!r}. {error}") from None
    branch = repository.current_branch()
    if branch in (repository.default_branch(), repository.base_branch()):
        repository.switch_to_base()
    return repository, loaded


def _save_log(
    workspace: IssueWorkspace, issue: Issue, model: ModelSettings
) -> tuple[Log, Planning, bool]:
    """Start one planning entry and say whether the issue had no run yet."""
    log = workspace.read_log() or new_issue_log(issue)
    unplanned = not log["runs"]
    if log.get("status") == "new":
        # Until the plan is written, a failed planning is what the log shows.
        log["status"] = "failed"
    log["issue"] = {
        "url": issue.reference.url,
        "number": issue.reference.number,
        "title": issue.title,
    }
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


def plan_issue(reference: IssueReference) -> str:
    """Save the issue's plan in the store and return it.

    The issue is read first, so a wrong URL leaves no folder behind.
    """
    account = github_account()
    github = GitHub(account)
    issue = github.issue(reference)
    with workspace_store().hold(reference), repository_scope():
        try:
            return _write_plan(reference, issue, github, None)
        finally:
            workspace = issue_workspace(reference)
            if (log := workspace.read_log()) is not None:
                record_usage(workspace, log)


def plan_held(reference: IssueReference, guidance: Comment | None = None) -> str:
    """Plan the issue as `plan_issue` does, for a caller that holds its lock.

    `guidance` is a person's `/wonka plan` comment for the planning agent.
    """
    github = GitHub(github_account())
    with repository_scope():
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
        logger.warning(
            "Found code that no toolchain runs: %s",
            toolchain.uncovered_warning(slug, missing).removesuffix("."),
        )


def _candidates(issue: Issue, log: Log | None) -> tuple[str, ...]:
    """Return the repositories the plan may change.

    A log records them the first time Wonka takes the issue, so a later label
    does not move it; once a run started, only the repository it changes is
    left.
    """
    if log is None:
        return candidate_repositories(issue)
    candidates = log.get("candidates")
    if log["runs"] or not candidates:
        return (log["repository"],)
    return tuple(candidates)


def _folders(repository: Repository, slug: str) -> Sequence[toolchain.Toolchain]:
    """Return a candidate's toolchains, none when it has none Wonka can run."""
    try:
        return toolchain.resolve(repository.path, slug)
    except toolchain.ToolchainError as error:
        logger.debug("plan: no toolchain in %s: %s", slug, error)
        return ()


def _read_guidance(
    workspace: IssueWorkspace, repositories: dict[str, Repository]
) -> tuple[str, str]:
    """Return the guidelines and lessons of each repository the plan may change.

    With several, each repository's part is introduced by its name.
    """
    guidelines: list[str] = []
    lessons: list[str] = []
    for slug, repository in repositories.items():
        named = f"For the repository {slug}:\n" if len(repositories) > 1 else ""
        if found := guidelines_section(repository):
            guidelines.append(named + found)
        if found := Lessons(workspace.store, slug).section("implement", "review"):
            lessons.append(named + found)
    return prompts.join(guidelines), prompts.join(lessons)


def _submodules(repositories: dict[str, Repository]) -> str:
    """List the submodules of each repository the plan may change, if any.

    With several, each path starts with its repository's folder, as the
    planning agent's tools name it.
    """
    paths = [
        f"{slug}/{path}" if len(repositories) > 1 else path
        for slug, repository in repositories.items()
        for path in repository.submodules()
    ]
    if not paths:
        return ""
    return (
        f"{prompts.submodules(paths)}\n"
        "Never plan an edit inside one, or a change of the commit it points to. "
        "When the issue needs either, say so under "
        f"`{FOR_A_PERSON}`, naming the submodule and the change."
    )


def _check(plan: str, slugs: Sequence[str], own: str) -> str | None:
    """Return the repository among `slugs` the plan names, or None.

    Raises `ValueError` for a plan that cannot be kept. A split's pieces may
    go to any repository `[github]` `code_repositories` lists, or the issue's
    own `own` without it. An implementation plan of an issue that may change
    several repositories names one of them under `## Repository`.
    """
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
    if problems := split_problems(plan, code_repositories() or (own,)):
        raise ValueError(
            f"The model returned a split that was not kept: {'; '.join(problems)}."
        )
    if len(slugs) == 1 or not carried_out(plan):
        return None
    named = plan_repository(plan)
    if named not in slugs:
        raise ValueError(
            f"The model returned a plan whose `## Repository` names "
            f"{named or 'nothing'}, not one of {', '.join(slugs)}, so it was "
            "not kept."
        )
    return named


def _write_plan(
    reference: IssueReference,
    issue: Issue,
    github: GitHub,
    guidance: Comment | None,
) -> str:
    account = github.account
    workspace = issue_workspace(reference)
    logger.info(
        "Started planning issue #%d %r (comments: %d) in workspace %s",
        reference.number,
        issue.title,
        len(issue.comments),
        workspace.root,
    )
    earlier_log = workspace.read_log()
    slugs = _candidates(issue, earlier_log)
    # The base is fixed once the issue has a plan; until then its `Base:`
    # line names it.
    planned = workspace.store.plan(reference) is not None
    if planned and earlier_log is not None:
        base = earlier_log.get("base")
    else:
        base = named_base(reference, issue.body)
    toolchains: Sequence[toolchain.Toolchain] = ()
    if len(slugs) == 1:
        repository, loaded = _prepare_repository(
            workspace.repository, slugs[0], account, base, reference, configured=True
        )
        # An unrecognized repository, or a Go one with no sandbox, stops here,
        # before the planning model is called.
        toolchains = toolchain.resolve(repository.path, slugs[0])
        _warn_uncovered(github, slugs[0], toolchains)
        repositories = {slugs[0]: repository}
        readable, clones = repository.path, False
        folders = {slugs[0]: toolchains}
    else:
        # Each clone sits under its `<owner>/<repo>` path; the repository the
        # plan names is cloned again for its work, so these stay as they are.
        # Until the plan names one, the operator's settings alone apply.
        repositories = {
            slug: _prepare_repository(
                workspace.candidates / slug, slug, account, base, reference
            )[0]
            for slug in slugs
        }
        readable, clones = workspace.candidates, True
        loaded = Loaded()
        folders = {
            slug: _folders(repository, slug)
            for slug, repository in repositories.items()
        }
    guidelines, lessons = _read_guidance(workspace, repositories)
    model = model_settings(["plan"])["plan"]
    log, entry, unplanned = _save_log(workspace, issue, model)
    if planned:
        kept = base or next(iter(repositories.values())).base_branch()
        report_kept_base(github, log, reference, issue.body, kept)
    elif base:
        log["base"] = base
    else:
        log.pop("base", None)
    record(log, loaded, toolchains)
    report(github, log, loaded, reference.slug, reference.number)
    workspace.write_log(log)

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
            system_prompt=f"{prompts.load('plan.md')}\n\n{instructions(folders)}",
            tools=reading_tools(readable, clones=clones),
            request=_issue_text(
                issue,
                slugs,
                _submodules(repositories),
                guidelines,
                lessons,
                trust(),
                guidance,
                _earlier_attempt(workspace, log),
            ),
            max_steps=model.max_agent_steps,
            max_seconds=agent_timeout(),
            on_progress=save_progress,
        )
    named = _check(plan, slugs, reference.slug)
    requested(plan, folders[named or slugs[0]])
    if named is not None:
        # The issue changes the repository its plan names.
        log["repository"] = named
        workspace.write_log(log)
    workspace.store.save_plan(reference, plan)
    logger.debug("plan: saved %d characters", len(plan))
    # A new plan reads the issue as it is now, so no conflict of the last stays.
    log["issue_sha256"] = issue_hash(issue.body)
    log.pop("criteria_conflicts", None)
    workspace.write_log(log)
    if unplanned:
        log["status"] = "planned"
        workspace.write_log(log)
    return plan


def edit_plan(reference: IssueReference) -> int:
    """Open the issue's stored plan in `$EDITOR`, and save it once it closes.

    The issue is held meanwhile, so no call carries out a plan being edited.
    A changed plan is applied again by the next `apply` or `work`, since its
    fingerprint changed. An editor that fails, or leaves the plan empty,
    changes nothing.
    """
    store = workspace_store()
    with store.hold(reference):
        plan = store.plan(reference)
        if plan is None:
            raise ValueError(
                f"{reference.url} has no plan. Create it with `wonka plan "
                f"{reference.url}` first."
            )
        edited = edit_text(plan, f"wonka-plan-{reference.number}-")
        if not edited.strip():
            raise ValueError("The edited plan is empty, so the plan was kept.")
        if edited == plan:
            print("The plan is unchanged.")
            return 0
        store.save_plan(reference, edited)
    print(f"Saved the plan of {reference.url}.")
    return 0


@explained
def run(args: argparse.Namespace) -> int:
    reference = IssueReference.read(args.issue, github_host())
    if args.edit:
        return edit_plan(reference)
    plan = plan_issue(reference)
    print(plan)
    reason = refusal(plan)
    if reason is None:
        return 0
    print(f"The issue was refused: {reason}", file=sys.stderr)
    return 1

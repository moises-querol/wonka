"""What the steps of one `apply` call share."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field

from langchain.tools import BaseTool

from wonka import agent, prompts
from wonka.agent import AgentProgress
from wonka.apply.cancel import CancelledError
from wonka.environment import install_dependencies
from wonka.git import Check, Comment, Repository
from wonka.guidelines import guidelines_section
from wonka.lessons import Lessons
from wonka.models import ModelFactory
from wonka.providers import ModelSettings
from wonka.settings import (
    agent_timeout,
    command_timeout,
    max_tokens_per_repository_per_day,
)
from wonka.toolchain import Toolchain
from wonka.toolchain import resolve as resolve_toolchain
from wonka.tools import repository_tools
from wonka.workspace.audit import audit_log
from wonka.workspace.budget import daily_tokens_spent, record_daily_tokens, spent_tokens
from wonka.workspace.issue import IssueLog, IssueWorkspace, record_times
from wonka.workspace.log import AgentEntry, Log, ModelCall, new_model_call


class DailyBudgetError(Exception):
    """Its repository reached the day's token limit, so no run goes on now."""


def start_daily_count(workspace: IssueWorkspace, log: Log) -> None:
    """Leave out of the daily total what an issue never counted already spent.

    Nothing says on which day those tokens were spent, so none count as today's.
    """
    if "budget_counted" not in log:
        log["budget_counted"] = spent_tokens(log)
        workspace.write_log(log, touch=False)


def settle_daily_spend(workspace: IssueWorkspace, log: Log) -> None:
    """Add an issue's newly spent tokens to its repository's daily total.

    They are added with no limit set too, so one set later counts the whole day.

    `budget_counted` is how much of the issue's spend was already added, so the
    same tokens are never counted twice after a restart.
    """
    spent = spent_tokens(log)
    counted = log.get("budget_counted", 0)
    if spent <= counted:
        return
    record_daily_tokens(workspace.store, log["repository"], spent - counted)
    log["budget_counted"] = spent
    # Counting the spend is not progress; the run that spent it was.
    workspace.write_log(log, touch=False)


def latest_report(log: Log) -> str:
    """The report of the newest round that has one, in any run; empty if none."""
    return next(
        (
            entry["report"]
            for run in reversed(log["runs"])
            for entry in reversed(run["rounds"])
            if "report" in entry
        ),
        "",
    )


@dataclass(frozen=True)
class Work:
    """What every round of one `apply` call works with.

    `cancelled` says whether a person asked, since the run started, to end it.
    `installed` holds the folders whose toolchains this call has installed.
    """

    repository: Repository
    workspace: IssueWorkspace
    log: IssueLog
    plan: str
    comments: Sequence[Comment]
    checks: Sequence[Check]
    models: Mapping[str, ModelSettings]
    cancelled: Callable[[], bool]
    installed: set[str] = field(default_factory=set)

    def check_cancelled(self) -> None:
        """Stop at a safe boundary before more work is started or published."""
        if self.cancelled():
            raise CancelledError

    def check_budget(self) -> None:
        """Stop at a safe boundary once its repository is over the day's limit.

        The issue's newly spent tokens join the repository's daily total first,
        so the day's check counts this run too.
        """
        settle_daily_spend(self.workspace, self.log.data)
        limit = max_tokens_per_repository_per_day()
        if (
            limit is not None
            and daily_tokens_spent(self.workspace.store, self.log.code_slug) >= limit
        ):
            raise DailyBudgetError

    @property
    def guidelines(self) -> str:
        """The repository's guidelines, as a section of an agent's request."""
        return guidelines_section(self.repository)

    @property
    def written_guidelines(self) -> str:
        """The guidelines without the skill index, which says nothing on commits."""
        return guidelines_section(self.repository, skills=False)

    @property
    def lessons(self) -> Lessons:
        return Lessons(self.workspace.store, self.log.code_slug)

    @property
    def toolchains(self) -> tuple[Toolchain, ...]:
        """The repository's toolchains, detected from the clone as it is now."""
        return resolve_toolchain(self.repository.path, self.log.code_slug)

    def install(self, *, every: bool = False) -> None:
        """Install the toolchains of folders not installed yet, or `every` one.

        A round may add a folder's lock file, whose toolchain then needs its
        install before its tests run. An install that changes a protected path
        raises `ProtectedChangeError`.
        """
        toolchains = [
            toolchain
            for toolchain in self.toolchains
            if every or toolchain.folder not in self.installed
        ]
        install_dependencies(self.repository.path, toolchains, command_timeout())
        self.repository.check_protected(committed=False)
        self.installed.update(toolchain.folder for toolchain in toolchains)

    def history(self) -> str:
        """Return the audit log as a section of an agent's request, if any."""
        history = audit_log(self.log.data)
        return prompts.fence("audit_log", history) if history else ""

    def report(self) -> str:
        """Return the implementation agent's latest report."""
        return latest_report(self.log.data)

    @contextmanager
    def model_call(self, role: str) -> Iterator[ModelCall]:
        """Log a model call made outside the agents in the current run.

        The block sets the call's `usage`; its start and finish are recorded
        as `record_times` does.
        """
        call = new_model_call(role, self.models[role])
        self.log.data["runs"][-1]["model_calls"].append(call)
        with record_times(call, self.log.save):
            yield call

    def run_agent(
        self,
        role: str,
        name: str,
        request: str,
        entry: AgentEntry,
        tools: list[BaseTool] | None = None,
    ) -> str:
        """Run the agent of `role` on the clone, logging its progress in `entry`.

        Its system prompt is `<role>.md`, and `tools` default to every repository
        tool. Raises `StepLimitError` and
        `TimeLimitError` as `agent.run_agent` does. `entry` records when the
        agent started and finished, as `record_times` does.
        """
        model = self.models[role]
        entry["settings"] = model.logged
        entry["max_steps"] = model.max_agent_steps
        toolchains = self.toolchains
        with record_times(entry, self.log.save):
            return agent.run_agent(
                name=name,
                model=ModelFactory.create(model),
                system_prompt=prompts.load(f"{role}.md", toolchains),
                tools=tools
                or repository_tools(
                    self.repository.path, toolchains, command_timeout()
                ),
                request=request,
                max_steps=model.max_agent_steps,
                max_seconds=agent_timeout(),
                on_progress=lambda progress: self.record(entry, progress),
            )

    def record(self, entry: AgentEntry, progress: AgentProgress) -> None:
        """Write an agent's tool calls, token usage, and limit so far to the log."""
        entry["tool_calls"] = progress.tool_calls
        entry["usage"] = progress.usage
        if progress.limit:
            entry["limit"] = progress.limit
        if progress.requests:
            entry["requests"] = progress.requests
        if progress.retries:
            entry["retries"] = progress.retries
        self.log.save()

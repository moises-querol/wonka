"""What the steps of one `apply` call share."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field

from langchain.tools import BaseTool

from wonka import agent, prompts
from wonka.agent import AgentProgress
from wonka.apply.cancel import CancelledError
from wonka.apply.dependencies import UncheckedError, install
from wonka.git import (
    Check,
    Comment,
    GitError,
    Repository,
    Terms,
    UnreachableError,
    is_passing,
)
from wonka.guidelines import guidelines_section
from wonka.lessons import Lessons
from wonka.models import ModelFactory, is_out_of_credit, is_unavailable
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
from wonka.workspace.budget import daily_tokens_spent
from wonka.workspace.issue import IssueLog, IssueWorkspace, record_times
from wonka.workspace.log import (
    OUT_OF_CREDIT,
    UNAVAILABLE,
    AgentEntry,
    Log,
    ModelCall,
    new_model_call,
)
from wonka.workspace.usage import record_usage


class DailyBudgetError(Exception):
    """Its repository reached the day's token limit, so no run goes on now."""


def failed_outcome(error: BaseException) -> str:
    """The outcome of a run an error ended: whether the model account ran out,
    a third party stopped it for now, or the work failed."""
    if is_out_of_credit(error):
        return OUT_OF_CREDIT
    if (
        isinstance(error, (UnreachableError, UncheckedError))
        or (isinstance(error, GitError) and is_passing(error))
        or is_unavailable(error)
    ):
        return UNAVAILABLE
    return "error"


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
    terms: Terms
    installed: set[str] = field(default_factory=set)

    def check_cancelled(self) -> None:
        """Stop at a safe boundary before more work is started or published."""
        if self.cancelled():
            raise CancelledError

    def check_budget(self) -> None:
        """Stop at a safe boundary once its repository is over the day's limit.

        What the issue used is saved first, so the day's check counts this run
        too.
        """
        record_usage(self.workspace, self.log.data)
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
    def submodules(self) -> str:
        """The repository's submodules, as a section of an agent's request."""
        return prompts.submodules(self.repository.submodules())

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
        raises `ProtectedChangeError`, and one that changes a submodule
        `SubmoduleChangeError`.
        """
        toolchains = [
            toolchain
            for toolchain in self.toolchains
            if every or toolchain.folder not in self.installed
        ]
        install(self.repository, toolchains, self.log)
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
                system_prompt=prompts.load(f"{role}.md", toolchains, self.terms),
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

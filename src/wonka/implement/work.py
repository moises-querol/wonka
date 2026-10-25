"""What the steps of one `implement` call share."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from wonka import agent, prompts
from wonka.agent import AgentProgress
from wonka.git import Check, Comment, Repository
from wonka.guidelines import guidelines_section
from wonka.lessons import Lessons
from wonka.models import ModelFactory, ModelSettings
from wonka.settings import command_timeout
from wonka.tools import repository_tools
from wonka.workspace import AgentEntry, IssueLog, IssueWorkspace, audit_log


@dataclass(frozen=True)
class Work:
    """What every round of one `implement` call works with."""

    repository: Repository
    workspace: IssueWorkspace
    log: IssueLog
    plan: str
    comments: Sequence[Comment]
    checks: Sequence[Check]
    models: Mapping[str, ModelSettings]

    @property
    def guidelines(self) -> str:
        """The repository's guidelines, as a section of an agent's request."""
        return guidelines_section(self.repository)

    @property
    def lessons(self) -> Lessons:
        return Lessons(self.workspace.lessons)

    def history(self) -> str:
        """Return the audit log as a section of an agent's request, if any."""
        history = audit_log(self.log.data)
        return prompts.fence("audit_log", history) if history else ""

    def report(self) -> str:
        """Return the implementation agent's latest report."""
        return self.workspace.report.read_text(encoding="utf-8")

    def record_model_call(self, role: str, usage: dict[str, object]) -> None:
        """Add a model call made outside the agents to the current run."""
        self.log.data["runs"][-1]["model_calls"].append(
            {"purpose": role, "model": self.models[role].label, "usage": usage}
        )
        self.log.save()

    def run_agent(self, role: str, name: str, request: str, entry: AgentEntry) -> str:
        """Run the agent of `role` on the clone, logging its progress in `entry`.

        Its system prompt is `<role>.md`. Raises `StepLimitError` as
        `agent.run_agent` does.
        """
        model = self.models[role]
        return agent.run_agent(
            name=name,
            model=ModelFactory.create(model),
            system_prompt=prompts.load(f"{role}.md"),
            tools=repository_tools(self.repository.path, command_timeout()),
            request=request,
            max_steps=model.max_agent_steps,
            on_progress=lambda progress: self.record(entry, progress),
        )

    def record(self, entry: AgentEntry, progress: AgentProgress) -> None:
        """Write an agent's tool calls and token usage so far to the log."""
        entry["tool_calls"] = progress.tool_calls
        entry["usage"] = progress.usage
        self.log.save()

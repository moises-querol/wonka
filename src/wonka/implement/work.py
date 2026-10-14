"""What the steps of one `implement` call share."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel

from wonka.agent import AgentProgress
from wonka.git import Check, Comment, Repository
from wonka.workspace import IssueLog, IssueWorkspace, audit_log


@dataclass(frozen=True)
class Work:
    """What every round of one `implement` call works with."""

    repository: Repository
    workspace: IssueWorkspace
    log: IssueLog
    plan: str
    comments: Sequence[Comment]
    checks: Sequence[Check]
    model: BaseChatModel
    review_model: BaseChatModel

    def history(self) -> str:
        """Return the audit log as a section of an agent's request, if any."""
        history = audit_log(self.log.data)
        return f"Audit log of the work so far:\n{history}" if history else ""

    def report(self) -> str:
        """Return the implementation agent's latest report."""
        return self.workspace.report.read_text(encoding="utf-8")

    def record_model_call(self, purpose: str, usage: dict[str, object]) -> None:
        """Add a model call made outside the agents to the current run."""
        self.log.data["runs"][-1]["model_calls"].append(
            {"purpose": purpose, "usage": usage}
        )
        self.log.save()

    def record(self, entry: dict[str, object], progress: AgentProgress) -> None:
        """Write an agent's tool calls and token usage so far to the log."""
        entry["tool_calls"] = progress.tool_calls
        entry["usage"] = progress.usage
        self.log.save()

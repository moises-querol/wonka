"""Review of the changes against the plan's acceptance criteria."""

from __future__ import annotations

from collections.abc import Callable

from langchain.tools import tool
from langchain_core.language_models import BaseChatModel

from wonka import prompts
from wonka.agent import AgentProgress, StepLimitError, run_agent
from wonka.git import Repository
from wonka.tools import reading_tools
from wonka.workspace import Criterion

MAX_DIFF_CHARS = 60_000


def _unfinished(evidence: str) -> Criterion:
    """An unmet verdict standing for the criteria a review did not get to."""
    return {
        "criterion": "Every acceptance criterion has a verdict",
        "met": False,
        "evidence": evidence,
    }


def review(
    *,
    model: BaseChatModel,
    repository: Repository,
    plan: str,
    history: str,
    max_steps: int,
    on_progress: Callable[[AgentProgress], None],
) -> list[Criterion]:
    """Ask the review agent for a verdict on every acceptance criterion.

    The review agent is separate from the implementation agent: it has its own
    model, prompt, and conversation, and can only read the repository. It
    reports through a tool, so the verdicts do not have to be parsed out of
    prose.
    """
    verdicts: list[Criterion] = []

    @tool
    def record_criterion(criterion: str, met: bool, evidence: str) -> str:
        """Record whether one acceptance criterion of the plan is met."""
        verdicts.append({"criterion": criterion, "met": met, "evidence": evidence})
        return "Recorded."

    diff = repository.diff()
    sections = [
        f"Implementation plan:\n{plan}",
        f"Changes against the default branch:\n{diff[:MAX_DIFF_CHARS]}",
        history,
    ]
    request = "\n\n".join(section for section in sections if section)
    try:
        run_agent(
            name="review",
            model=model,
            system_prompt=prompts.load("review.md"),
            tools=[*reading_tools(repository.path), record_criterion],
            request=request,
            max_steps=max_steps,
            on_progress=on_progress,
        )
    except StepLimitError:
        # Verdicts recorded so far may not cover every criterion, so the review
        # fails and the audit log says why.
        return [
            *verdicts,
            _unfinished(
                "The review reached its step limit before recording all of its "
                "verdicts."
            ),
        ]
    return verdicts or [_unfinished("The review ended without recording a verdict.")]

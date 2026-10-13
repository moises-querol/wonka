"""Review of the changes against the plan's acceptance criteria."""

from __future__ import annotations

from collections.abc import Callable

from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.tools import tool
from langchain_core.language_models import BaseChatModel

from wonka import prompts
from wonka.agent import AgentProgress, run_agent
from wonka.git import Repository
from wonka.implement.requests import review_request
from wonka.tools import reading_tools

MAX_DIFF_CHARS = 60_000
UNFINISHED = {
    "criterion": "Every acceptance criterion has a verdict",
    "met": False,
    "evidence": "The review ended before recording all of its verdicts.",
}


def review(
    *,
    model: BaseChatModel,
    repository: Repository,
    plan: str,
    history: str,
    max_iterations: int,
    on_progress: Callable[[AgentProgress], None],
) -> list[dict[str, object]]:
    """Ask the review agent for a verdict on every acceptance criterion.

    The review agent is separate from the implementation agent: it has its own
    model, prompt, and conversation, and can only read the repository. It
    reports through a tool, so the verdicts do not have to be parsed out of
    prose.
    """
    verdicts: list[dict[str, object]] = []

    @tool
    def record_criterion(criterion: str, met: bool, evidence: str) -> str:
        """Record whether one acceptance criterion of the plan is met."""
        verdicts.append({"criterion": criterion, "met": met, "evidence": evidence})
        return "Recorded."

    diff = repository.diff(f"origin/{repository.default_branch()}")
    try:
        run_agent(
            model=model,
            system_prompt=prompts.load("review.md"),
            tools=[*reading_tools(repository.path), record_criterion],
            request=review_request(plan, diff[:MAX_DIFF_CHARS], history),
            max_iterations=max_iterations,
            on_progress=on_progress,
        )
    except ModelCallLimitExceededError:
        # Verdicts recorded so far may not cover every criterion.
        verdicts.append(dict(UNFINISHED))
    if not verdicts:
        verdicts.append(dict(UNFINISHED))
    return verdicts

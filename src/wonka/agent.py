"""LangChain tool-calling agent shared by the commands."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_core.callbacks.usage import get_usage_metadata_callback
from langchain_core.language_models import BaseChatModel


def _final_message(result: object) -> str:
    messages = result.get("messages", []) if isinstance(result, dict) else []
    return str(messages[-1].text) if messages else ""


def run_agent(
    *,
    model: BaseChatModel,
    system_prompt: str,
    tools: Sequence[Callable[..., str]],
    request: str,
    max_iterations: int,
    record_usage: Callable[[dict[str, object]], None],
) -> str:
    """Run an agent on one request and return its final message.

    `record_usage` receives the token usage by model when the agent stops,
    including when it stops with an error.
    """
    agent = create_agent(
        model=model,
        tools=list(tools),
        system_prompt=system_prompt,
        middleware=[
            ModelCallLimitMiddleware(
                run_limit=max_iterations,
                exit_behavior="error",
            )
        ],
    )
    with get_usage_metadata_callback() as usage:
        try:
            result = agent.invoke(
                {"messages": [{"role": "user", "content": request}]},
                {"recursion_limit": max_iterations * 4},
            )
        finally:
            record_usage(usage.usage_metadata)
    return _final_message(result)

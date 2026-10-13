"""LangChain model calls shared by the commands."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_core.callbacks.usage import get_usage_metadata_callback
from langchain_core.language_models import BaseChatModel

# Arguments left out of the log: file contents would make it huge.
_OMITTED_ARGUMENTS = {"content"}
_MAX_ARGUMENT_CHARS = 200


@dataclass(frozen=True)
class AgentProgress:
    """What an agent has done so far in one run."""

    tool_calls: list[dict[str, object]]
    usage: dict[str, object]


def _messages(state: object) -> list[object]:
    return state.get("messages", []) if isinstance(state, dict) else []


def _tool_calls(state: object) -> list[dict[str, object]]:
    """Summarise the tool calls made so far, without the content they carried."""
    calls: list[dict[str, object]] = []
    for message in _messages(state):
        for call in getattr(message, "tool_calls", None) or []:
            summary: dict[str, object] = {"tool": call["name"]}
            for name, value in call.get("args", {}).items():
                if name in _OMITTED_ARGUMENTS:
                    continue
                if isinstance(value, str):
                    value = value[:_MAX_ARGUMENT_CHARS]
                summary[name] = value
            calls.append(summary)
    return calls


def _final_message(state: object) -> str:
    messages = _messages(state)
    return str(messages[-1].text) if messages else ""


def run_agent(
    *,
    model: BaseChatModel,
    system_prompt: str,
    tools: Sequence[Callable[..., str]],
    request: str,
    max_iterations: int,
    on_progress: Callable[[AgentProgress], None],
) -> str:
    """Run a tool-calling agent on one request and return its final message.

    `on_progress` receives the tool calls and token usage so far after every
    step, and once more when the agent stops, including when it stops with an
    error.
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
    state: object = None
    with get_usage_metadata_callback() as usage:
        try:
            for state in agent.stream(
                {"messages": [{"role": "user", "content": request}]},
                {"recursion_limit": max_iterations * 4},
                stream_mode="values",
            ):
                on_progress(
                    AgentProgress(_tool_calls(state), dict(usage.usage_metadata))
                )
        finally:
            on_progress(AgentProgress(_tool_calls(state), dict(usage.usage_metadata)))
    return _final_message(state)


def complete(
    *, model: BaseChatModel, system_prompt: str, request: str
) -> tuple[str, dict[str, object]]:
    """Make one model call without tools; return its text and token usage."""
    with get_usage_metadata_callback() as usage:
        response = model.invoke([("system", system_prompt), ("user", request)])
    return str(response.text), dict(usage.usage_metadata)

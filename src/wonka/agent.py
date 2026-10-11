"""LangChain model and implementation-agent setup."""

from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_openai import ChatOpenAI

from wonka.tools import repository_tools, run_pytest


def build_model(model: str, reasoning_effort: str, timeout: int) -> ChatOpenAI:
    """Build the single OpenAI-backed model used by Wonka."""
    return ChatOpenAI(
        model=model,
        reasoning_effort=reasoning_effort,
        timeout=timeout,
        max_retries=0,
        use_responses_api=True,
    )


def run_implementation(
    *,
    model: ChatOpenAI,
    system_prompt: str,
    plan: str,
    repository: Path,
    command_timeout: int,
    max_iterations: int,
) -> CompletedProcess[str]:
    """Run the repository-scoped LangChain agent for one implementation plan."""
    agent = create_agent(
        model=model,
        tools=repository_tools(repository, command_timeout),
        system_prompt=system_prompt,
        middleware=[
            ModelCallLimitMiddleware(
                run_limit=max_iterations,
                exit_behavior="error",
            )
        ],
    )
    agent.invoke(
        {
            "messages": [
                {
                    "role": "user",
                    "content": (
                        f"Repository: {repository}\n\nImplementation plan:\n{plan}"
                    ),
                }
            ]
        },
        {"recursion_limit": max_iterations * 4},
    )
    return run_pytest(repository, command_timeout)

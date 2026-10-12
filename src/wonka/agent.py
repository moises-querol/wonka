"""LangChain model and implementation-agent setup."""

from __future__ import annotations

import json
from pathlib import Path
from subprocess import CompletedProcess

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_core.callbacks.usage import get_usage_metadata_callback
from langchain_core.language_models import BaseChatModel

from wonka.tools import repository_tools, run_pytest


def _final_report(result: object) -> str:
    messages = result.get("messages", []) if isinstance(result, dict) else []
    return str(messages[-1].text) if messages else ""


def run_implementation(
    *,
    model: BaseChatModel,
    system_prompt: str,
    plan: str,
    usage_path: Path,
    report_path: Path,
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
    with get_usage_metadata_callback() as usage:
        try:
            result = agent.invoke(
                {
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                f"Repository: {repository}\n\n"
                                f"Implementation plan:\n{plan}"
                            ),
                        }
                    ]
                },
                {"recursion_limit": max_iterations * 4},
            )
        finally:
            usage_path.write_text(
                json.dumps({"models": usage.usage_metadata}, indent=2, sort_keys=True)
                + "\n",
                encoding="utf-8",
            )
    report_path.write_text(_final_report(result), encoding="utf-8")
    return run_pytest(repository, command_timeout)

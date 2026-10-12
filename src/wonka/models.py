"""Simple factory for supported chat models."""

from __future__ import annotations

import os

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI

OLLAMA_BASE_URL = "http://localhost:11434/v1"


class ModelFactory:
    """Create the LangChain model selected by its configured name."""

    @staticmethod
    def create(name: str, reasoning_effort: str, timeout: int) -> BaseChatModel:
        """Construct the configured provider's chat model."""
        match ModelFactory._provider_for(name):
            case "anthropic":
                return ChatAnthropic(
                    model=name,
                    reasoning_effort=reasoning_effort,
                    timeout=timeout,
                    max_retries=0,
                )
            case "openai":
                return ChatOpenAI(
                    model=name,
                    reasoning_effort=reasoning_effort,
                    timeout=timeout,
                    max_retries=0,
                    use_responses_api=True,
                )
            case "mimo":
                return ChatOpenAI(
                    model=name,
                    api_key=os.environ["MIMO_API_KEY"],
                    base_url="https://api.xiaomimimo.com/v1",
                    reasoning_effort=reasoning_effort,
                    timeout=timeout,
                    max_retries=0,
                    use_responses_api=True,
                )
            case "ollama":
                return ChatOpenAI(
                    model=name.split(":", 1)[1],
                    api_key="ollama",
                    base_url=os.getenv("OLLAMA_BASE_URL") or OLLAMA_BASE_URL,
                    reasoning_effort=reasoning_effort,
                    timeout=timeout,
                    max_retries=0,
                    use_responses_api=False,
                )
            case provider:
                raise ValueError(f"Unsupported model provider: {provider}")

    @staticmethod
    def required_api_key(name: str) -> str | None:
        """Return the credential variable a model requires, or None if keyless."""
        match ModelFactory._provider_for(name):
            case "anthropic":
                return "ANTHROPIC_API_KEY"
            case "openai":
                return "OPENAI_API_KEY"
            case "mimo":
                return "MIMO_API_KEY"
            case "ollama":
                return None
            case provider:
                raise ValueError(f"Unsupported model provider: {provider}")

    @staticmethod
    def _provider_for(name: str) -> str:
        """Resolve the provider from a supported model name."""
        if name.lower().startswith("ollama:"):
            return "ollama"
        if name.lower().startswith("claude"):
            return "anthropic"
        if name.lower().startswith("mimo-"):
            return "mimo"
        return "openai"

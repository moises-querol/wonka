"""Simple factory for supported chat models."""

from __future__ import annotations

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI


class ModelFactory:
    """Create the LangChain model selected by its configured name."""

    @staticmethod
    def create(
        name: str, reasoning_effort: str, timeout: int
    ) -> BaseChatModel:
        """Construct the configured OpenAI or Anthropic chat model."""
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
            case provider:
                raise ValueError(f"Unsupported model provider: {provider}")

    @staticmethod
    def required_api_key(name: str) -> str:
        """Return the credential environment variable required by a model."""
        match ModelFactory._provider_for(name):
            case "anthropic":
                return "ANTHROPIC_API_KEY"
            case "openai":
                return "OPENAI_API_KEY"
            case provider:
                raise ValueError(f"Unsupported model provider: {provider}")

    @staticmethod
    def _provider_for(name: str) -> str:
        """Resolve the provider from a supported model name."""
        if name.lower().startswith("claude"):
            return "anthropic"
        return "openai"

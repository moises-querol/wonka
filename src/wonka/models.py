"""Model providers, the settings of one model, and the chat models built from them."""

from __future__ import annotations

import os
from dataclasses import dataclass

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI

OLLAMA_BASE_URL = "http://localhost:11434/v1"
APIS = ("openai-chat", "openai-responses", "anthropic")
# Clients of keyless servers still insist on a key.
_NO_KEY = "no-key"


@dataclass(frozen=True)
class Provider:
    """A server that answers model requests, and how to reach it."""

    name: str
    api: str
    base_url: str | None = None
    api_key_env: str | None = None


def builtin_providers() -> dict[str, Provider]:
    """Return the providers Wonka knows without a config file."""
    return {
        "anthropic": Provider(
            "anthropic", "anthropic", api_key_env="ANTHROPIC_API_KEY"
        ),
        "openai": Provider("openai", "openai-responses", api_key_env="OPENAI_API_KEY"),
        "mimo": Provider(
            "mimo",
            "openai-responses",
            base_url="https://api.xiaomimimo.com/v1",
            api_key_env="MIMO_API_KEY",
        ),
        "ollama": Provider(
            "ollama",
            "openai-chat",
            base_url=os.getenv("OLLAMA_BASE_URL") or OLLAMA_BASE_URL,
        ),
    }


@dataclass(frozen=True)
class ModelSettings:
    """Everything one agent or model call needs to know about its model.

    A `reasoning_effort` of None leaves the field out of requests.
    """

    provider: Provider
    model: str
    reasoning_effort: str | None
    timeout: int
    max_agent_steps: int

    @property
    def label(self) -> str:
        """Name the model and its provider, as the log records them."""
        return f"{self.provider.name}:{self.model}"


class ModelFactory:
    """Create the LangChain chat model that model settings describe."""

    @staticmethod
    def create(settings: ModelSettings) -> BaseChatModel:
        provider = settings.provider
        options: dict[str, object] = {
            "model": settings.model,
            "api_key": (
                os.environ[provider.api_key_env] if provider.api_key_env else _NO_KEY
            ),
            "timeout": settings.timeout,
            "max_retries": 0,
        }
        if provider.base_url:
            options["base_url"] = provider.base_url
        if settings.reasoning_effort is not None:
            options["reasoning_effort"] = settings.reasoning_effort
        match provider.api:
            case "anthropic":
                return ChatAnthropic(**options)
            case "openai-responses":
                return ChatOpenAI(**options, use_responses_api=True)
            case "openai-chat":
                return ChatOpenAI(**options, use_responses_api=False)
            case api:
                raise ValueError(f"Unsupported model API: {api}")

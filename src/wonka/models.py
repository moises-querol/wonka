"""Model providers, the settings of one model, and the chat models built from them."""

from __future__ import annotations

import os
from dataclasses import dataclass

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

OLLAMA_BASE_URL = "http://localhost:11434/v1"
# Keys issued in mainland China work only at https://api.moonshot.cn/v1.
MOONSHOT_BASE_URL = "https://api.moonshot.ai/v1"
APIS = ("openai-chat", "openai-responses", "anthropic")
_ANTHROPIC_EFFORTS = ("max", "xhigh", "high", "medium", "low")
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
        "moonshot": Provider(
            "moonshot",
            "openai-chat",
            base_url=os.getenv("MOONSHOT_BASE_URL") or MOONSHOT_BASE_URL,
            api_key_env="MOONSHOT_API_KEY",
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
        api_key = os.environ[provider.api_key_env] if provider.api_key_env else _NO_KEY
        match provider.api:
            case "anthropic":
                effort = settings.reasoning_effort
                if effort is not None and effort not in _ANTHROPIC_EFFORTS:
                    raise ValueError(
                        f"Anthropic does not accept reasoning effort {effort!r} "
                        f"for {settings.label}; use one of {_ANTHROPIC_EFFORTS}."
                    )
                return ChatAnthropic(
                    model_name=settings.model,
                    api_key=SecretStr(api_key),
                    base_url=provider.base_url,
                    effort=effort,
                    timeout=settings.timeout,
                    stop=None,
                    max_retries=0,
                )
            case "openai-responses" | "openai-chat":
                return ChatOpenAI(
                    model=settings.model,
                    api_key=SecretStr(api_key),
                    base_url=provider.base_url,
                    reasoning_effort=settings.reasoning_effort,
                    timeout=settings.timeout,
                    max_retries=0,
                    use_responses_api=provider.api == "openai-responses",
                )
            case api:
                raise ValueError(f"Unsupported model API: {api}")

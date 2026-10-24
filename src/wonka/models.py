"""Model providers, the settings of one model, and the chat models built from them."""

from __future__ import annotations

import functools
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from langchain_anthropic import ChatAnthropic
from langchain_core.exceptions import ModelAPIError, ModelRateLimitError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

OLLAMA_BASE_URL = "http://localhost:11434/v1"
# Keys issued in mainland China work only at https://api.moonshot.cn/v1.
MOONSHOT_BASE_URL = "https://api.moonshot.ai/v1"
APIS = ("openai-chat", "openai-responses", "anthropic")
_ANTHROPIC_EFFORTS = ("max", "xhigh", "high", "medium", "low")
# Clients of keyless servers still insist on a key.
_NO_KEY = "no-key"
# A busy provider answers 429 or 5xx. Timeouts are not retried: each one already
# waited for the whole of the request's time limit.
_RETRYABLE = (ModelRateLimitError, ModelAPIError)
FIRST_RETRY_DELAY = 5
MAX_RETRY_DELAY = 60
logger = logging.getLogger(__name__)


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
            base_url=MOONSHOT_BASE_URL,
            api_key_env="MOONSHOT_API_KEY",
        ),
        "ollama": Provider(
            "ollama",
            "openai-chat",
            base_url=OLLAMA_BASE_URL,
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
    max_retries: int = 0

    @property
    def label(self) -> str:
        """Name the model and its provider, as the log records them."""
        return f"{self.provider.name}:{self.model}"


def retry_delay(retry: int, error: Exception) -> int:
    """Seconds to wait before a retry, the first being 1.

    The provider's Retry-After header decides when it sends one; otherwise the
    wait doubles from FIRST_RETRY_DELAY, up to MAX_RETRY_DELAY.
    """
    response = getattr(error, "response", None)
    header = response.headers.get("retry-after", "") if response is not None else ""
    if header.isdigit():
        return min(int(header), MAX_RETRY_DELAY)
    return min(FIRST_RETRY_DELAY * 2 ** (retry - 1), MAX_RETRY_DELAY)


def _with_retries(request: Callable[[], ChatResult], retries: int) -> ChatResult:
    for retry in range(1, retries + 1):
        try:
            return request()
        except _RETRYABLE as error:
            delay = retry_delay(retry, error)
            logger.debug(
                "model: %s; retry %d of %d in %ds", error, retry, retries, delay
            )
            time.sleep(delay)
    return request()


class _RetryingChatOpenAI(ChatOpenAI):
    retries: int = 0

    def _generate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        request = functools.partial(super()._generate, messages, *args, **kwargs)
        return _with_retries(request, self.retries)


class _RetryingChatAnthropic(ChatAnthropic):
    retries: int = 0

    def _generate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        request = functools.partial(super()._generate, messages, *args, **kwargs)
        return _with_retries(request, self.retries)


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
                return _RetryingChatAnthropic(
                    retries=settings.max_retries,
                    model_name=settings.model,
                    api_key=SecretStr(api_key),
                    base_url=provider.base_url,
                    effort=effort,
                    timeout=settings.timeout,
                    stop=None,
                    max_retries=0,
                )
            case "openai-responses" | "openai-chat":
                return _RetryingChatOpenAI(
                    retries=settings.max_retries,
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

"""Model providers, the settings of one model, and the chat models built from them."""

from __future__ import annotations

import functools
import logging
import os
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from langchain_anthropic import ChatAnthropic
from langchain_core.exceptions import ModelAPIError, ModelRateLimitError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGenerationChunk
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

APIS = ("openai-chat", "openai-responses", "anthropic")
# How hard a model reasons, in the only names the config uses: those of the
# OpenAI-compatible APIs, which their servers get unchanged.
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# The levels other APIs and providers name differently. One they lack becomes
# the nearest they have, rounding up.
_API_EFFORTS = {"anthropic": {"none": "low", "minimal": "low"}}
AnthropicEffort = Literal["low", "medium", "high", "xhigh", "max"]
# Kimi K3 and DeepSeek V4 take low, high, or max.
_LOW_HIGH_MAX_EFFORTS = {
    "none": "low",
    "minimal": "low",
    "medium": "high",
    "xhigh": "max",
}
# Clients of keyless servers still insist on a key.
_NO_KEY = "no-key"
# A busy provider answers 429 or 5xx. Timeouts are not retried: each one already
# waited for the whole of the request's time limit.
_RETRYABLE = (ModelRateLimitError, ModelAPIError)
# A 429 whose type or code names a quota says the account's credit or quota is
# spent, such as Moonshot's exceeded_current_quota_error or OpenAI's
# insufficient_quota, so a retry would fail the same way.
_SPENT = "quota"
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
    efforts: Mapping[str, str] | None = None
    """The levels of EFFORTS the provider names differently from its API."""
    max_output_tokens: int | None = None
    """The most tokens one answer may take, or None for the client's default."""

    def effort(self, effort: str) -> str:
        """Translate one of EFFORTS into the provider's own name for it."""
        renamed = {**_API_EFFORTS.get(self.api, {}), **(self.efforts or {})}
        return renamed.get(effort, effort)


def builtin_providers() -> dict[str, Provider]:
    """Return the providers Wonka knows without a config file."""
    return {
        "anthropic": Provider(
            "anthropic", "anthropic", api_key_env="ANTHROPIC_API_KEY"
        ),
        "openai": Provider("openai", "openai-responses", api_key_env="OPENAI_API_KEY"),
        "mimo": Provider(
            "mimo",
            # Not in MiMo's documentation, but it keeps the model's reasoning
            # across tool calls, as MiMo asks; the OpenAI Chat Completions
            # client drops it. Its documented Anthropic API at /anthropic
            # keeps it too.
            "openai-responses",
            base_url="https://api.xiaomimimo.com/v1",
            api_key_env="MIMO_API_KEY",
            # Far above any plan or tool call, thinking included, and far below
            # the ~130K tokens a model that loops writes before the server stops it.
            max_output_tokens=32_768,
        ),
        "moonshot": Provider(
            "moonshot",
            "openai-chat",
            # Keys issued in mainland China work only at https://api.moonshot.cn/v1.
            base_url="https://api.moonshot.ai/v1",
            api_key_env="MOONSHOT_API_KEY",
            efforts=_LOW_HIGH_MAX_EFFORTS,
        ),
        "deepseek": Provider(
            "deepseek",
            # Once a request carries tools, DeepSeek refuses every later one
            # that does not send back the model's reasoning: the Anthropic
            # client sends it back as thinking blocks, the OpenAI one drops it.
            "anthropic",
            base_url="https://api.deepseek.com/anthropic",
            api_key_env="DEEPSEEK_API_KEY",
            efforts=_LOW_HIGH_MAX_EFFORTS,
            # The Anthropic client does not know DeepSeek's models, so it would
            # cut their answers, reasoning included, at 4,096 tokens; DeepSeek
            # V4 allows 384K.
            max_output_tokens=65_536,
        ),
        "ollama": Provider(
            "ollama", "openai-chat", base_url="http://localhost:11434/v1"
        ),
    }


@dataclass(frozen=True)
class ModelSettings:
    """Everything one agent or model call needs to know about its model.

    `reasoning_effort` is the provider's own name for the level, or None to
    leave the field out of requests. `max_output_tokens` caps one answer, or
    None for the client's default. `profile` names where the settings came
    from, for people to read.
    """

    provider: Provider
    model: str
    reasoning_effort: str | None
    timeout: int
    max_agent_steps: int
    max_retries: int = 0
    max_output_tokens: int | None = None
    profile: str = field(default="", compare=False)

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


def _quota_spent(error: Exception) -> bool:
    """Whether the provider refused the request because the account ran out."""
    kinds = (getattr(error, "type", None), getattr(error, "code", None))
    return any(isinstance(kind, str) and _SPENT in kind for kind in kinds)


def _with_retries(
    stream: Callable[[], Iterator[ChatGenerationChunk]], retries: int
) -> Iterator[ChatGenerationChunk]:
    """Stream an answer, retrying a busy provider until its first chunk.

    A failure after the first chunk is raised, since a retry would repeat what
    was already streamed.
    """
    for retry in range(1, retries + 1):
        chunks = stream()
        try:
            first = next(chunks)
        except StopIteration:
            return
        except _RETRYABLE as error:
            if _quota_spent(error):
                raise
            delay = retry_delay(retry, error)
            logger.debug(
                "model: %s; retry %d of %d in %ds", error, retry, retries, delay
            )
            time.sleep(delay)
            continue
        yield first
        yield from chunks
        return
    yield from stream()


class _RetryingChatOpenAI(ChatOpenAI):
    retries: int = 0

    def _stream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> Iterator[ChatGenerationChunk]:
        stream = functools.partial(super()._stream, messages, *args, **kwargs)
        return _with_retries(stream, self.retries)


class _RetryingChatAnthropic(ChatAnthropic):
    retries: int = 0

    def _stream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> Iterator[ChatGenerationChunk]:
        stream = functools.partial(super()._stream, messages, *args, **kwargs)
        return _with_retries(stream, self.retries)


class ModelFactory:
    """Create the LangChain chat model that model settings describe."""

    @staticmethod
    def create(settings: ModelSettings) -> BaseChatModel:
        provider = settings.provider
        api_key = os.environ[provider.api_key_env] if provider.api_key_env else _NO_KEY
        effort = settings.reasoning_effort
        match provider.api:
            case "anthropic":
                model = _RetryingChatAnthropic(
                    retries=settings.max_retries,
                    model_name=settings.model,
                    api_key=SecretStr(api_key),
                    base_url=provider.base_url,
                    # Translated for Anthropic, unless a model's own names say
                    # otherwise; Anthropic rejects a name it does not know.
                    effort=cast(AnthropicEffort | None, effort),
                    timeout=settings.timeout,
                    stop=None,
                    max_retries=0,
                    # Streamed, so the timeout waits on each chunk, not on an
                    # answer that thinks for minutes.
                    streaming=True,
                    stream_usage=True,
                )
                # Set only with a cap, so the client keeps its own default.
                if settings.max_output_tokens:
                    model.max_tokens = settings.max_output_tokens
                return model
            case "openai-responses" | "openai-chat":
                return _RetryingChatOpenAI(
                    retries=settings.max_retries,
                    model=settings.model,
                    api_key=SecretStr(api_key),
                    base_url=provider.base_url,
                    reasoning_effort=effort,
                    # Sent as max_output_tokens on the Responses API.
                    max_completion_tokens=settings.max_output_tokens,
                    timeout=settings.timeout,
                    max_retries=0,
                    use_responses_api=provider.api == "openai-responses",
                    streaming=True,
                    stream_usage=True,
                )
            case api:
                raise ValueError(f"Unsupported model API: {api}")

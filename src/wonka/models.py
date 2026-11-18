"""Model providers, the settings of one model, and the chat models built from them."""

from __future__ import annotations

import functools
import logging
import os
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Literal, TypedDict, cast

import anthropic
import httpx
import httpx2
import openai
from langchain_anthropic import ChatAnthropic
from langchain_anthropic.chat_models import AnthropicInvalidRequestError
from langchain_core.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelRateLimitError,
    ModelTimeoutError,
)
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatGenerationChunk
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from wonka import reasoning_details
from wonka.retry import backoff

APIS = ("openai-chat", "openai-responses", "anthropic", "gemini")
# How hard a model reasons, in the only names the config uses: those of the
# OpenAI-compatible APIs, which their servers get unchanged.
EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
# The levels other APIs and providers name differently. One they lack becomes
# the nearest they have, rounding up.
_API_EFFORTS = {"anthropic": {"none": "low", "minimal": "low"}}
AnthropicEffort = Literal["low", "medium", "high", "xhigh", "max"]
GeminiEffort = Literal["minimal", "low", "medium", "high"]
# Kimi K3, DeepSeek V4, and GLM-5.3 take low, high, or max.
_LOW_HIGH_MAX_EFFORTS = {
    "none": "low",
    "minimal": "low",
    "medium": "high",
    "xhigh": "max",
}
# Gemini takes minimal, low, medium, or high.
_GEMINI_EFFORTS = {"none": "minimal", "xhigh": "high", "max": "high"}
# Where a message keeps what its server added to its tool calls, by call ID.
_TOOL_CALL_EXTRAS = "tool_call_extra_content"
# Clients of keyless servers still insist on a key.
_NO_KEY = "no-key"
# A busy provider answers 429 or 5xx; a request can also fail to connect or time
# out. The Anthropic and Gemini clients leave a timeout as it comes from the
# network, the Gemini one through httpx rather than httpx2.
_TIMEOUTS = (httpx2.TimeoutException, httpx.TimeoutException)
_RETRYABLE = (
    ModelRateLimitError,
    ModelAPIError,
    ModelConnectionError,
    ModelTimeoutError,
    *_TIMEOUTS,
)
# A type or code naming one of these says the account's credit or quota is
# spent, such as Moonshot's exceeded_current_quota_error, OpenAI's
# insufficient_quota, or DeepSeek's insufficient_balance_error, so a retry would
# fail the same way.
_SPENT = ("quota", "insufficient_balance")
# Z.ai's GLM answers a spent balance with a 429 whose body names error 1113,
# "Insufficient balance or no resource package", so it looks like a rate limit.
_SPENT_CODES = {"1113"}
# The attribute an out-of-credit error carries the refused model's label in.
_SPENT_MODEL = "wonka_spent_model"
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
        "gemini": Provider(
            "gemini",
            # Gemini's own API, unlike its OpenAI-compatible one, reports each
            # answer's tokens once rather than summed over its streamed chunks.
            "gemini",
            api_key_env="GEMINI_API_KEY",
            efforts=_GEMINI_EFFORTS,
        ),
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
        "qwen": Provider(
            "qwen",
            # Qwen asks for the model's reasoning back with each tool result:
            # the Anthropic client sends it, the OpenAI one drops it.
            "anthropic",
            # Keys work only in the region that issued them.
            base_url="https://ap-southeast-1.maas.qwencloudapi.com/apps/anthropic",
            api_key_env="QWEN_API_KEY",
            # The Anthropic client does not know Qwen's models, so it would cut
            # their answers at 4,096 tokens; Qwen 3.5 and later allow 64K.
            max_output_tokens=65_536,
        ),
        "zai": Provider(
            "zai",
            # GLM reasons between tool calls and wants that reasoning back
            # with each tool result: the Anthropic client sends it, the OpenAI
            # one drops it.
            "anthropic",
            # Keys issued on open.bigmodel.cn work only at
            # https://open.bigmodel.cn/api/anthropic.
            base_url="https://api.z.ai/api/anthropic",
            api_key_env="ZAI_API_KEY",
            efforts=_LOW_HIGH_MAX_EFFORTS,
            # The Anthropic client does not know GLM's models, so it would cut
            # their answers at 4,096 tokens; GLM-5.3 allows 128K.
            max_output_tokens=65_536,
        ),
        "openrouter": Provider(
            "openrouter",
            # Many makers' models behind one key, named `<maker>/<model>`. On
            # its Chat Completions API, Wonka keeps the reasoning details it
            # streams and sends them back between tool calls, as it asks.
            "openai-chat",
            base_url="https://openrouter.ai/api/v1",
            api_key_env="OPENROUTER_API_KEY",
            # Its OpenAI-style reasoning_effort stops at xhigh.
            efforts={"max": "xhigh"},
        ),
        "ollama": Provider(
            "ollama", "openai-chat", base_url="http://localhost:11434/v1"
        ),
    }


class LoggedSettings(TypedDict):
    """Which of the config's settings a step of the log ran with."""

    profile: str
    effort: str | None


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
    max_retries: int = 3
    max_output_tokens: int | None = None
    profile: str = field(default="", compare=False)

    @property
    def label(self) -> str:
        """Name the model and its provider, as the log records them."""
        return f"{self.provider.name}:{self.model}"

    @property
    def logged(self) -> LoggedSettings:
        """The profile and effort the log records beside the model."""
        return {"profile": self.profile, "effort": self.reasoning_effort}


def retry_delay(retry: int, error: Exception) -> float:
    """Seconds to wait before a retry, the first being 1.

    The provider's Retry-After header decides when it sends one; otherwise the
    wait backs off from FIRST_RETRY_DELAY, up to MAX_RETRY_DELAY.
    """
    response = getattr(error, "response", None)
    header = response.headers.get("retry-after", "") if response is not None else ""
    if header.isdigit():
        return min(int(header), MAX_RETRY_DELAY)
    return backoff(retry, FIRST_RETRY_DELAY, MAX_RETRY_DELAY)


def is_unavailable(error: BaseException) -> bool:
    """Whether a provider's failure may pass, unlike a bad key or a spent quota.

    A stream that breaks mid-answer raises the network's errors as they come.
    """
    passing = (
        *_RETRYABLE,
        httpx2.TransportError,
        httpx.TransportError,
        ConnectionError,
        TimeoutError,
    )
    return isinstance(error, passing) and not is_out_of_credit(error)


def is_out_of_credit(error: BaseException) -> bool:
    """Whether the provider refused the request because the account ran out.

    DeepSeek and Gemini say so with a 402, Anthropic with a 400 naming the
    balance, and GLM with a 429 whose body names error 1113. The Gemini client
    keeps the status only on the error it raised from.
    """
    if 402 in (
        getattr(error, "status_code", None),
        getattr(error.__cause__, "code", None),
    ):
        return True
    if isinstance(
        error, (AnthropicInvalidRequestError, anthropic.BadRequestError)
    ) and "credit balance" in str(error):
        return True
    body = getattr(error, "body", None)
    detail = body.get("error") if isinstance(body, dict) else None
    if isinstance(detail, dict) and detail.get("code") in _SPENT_CODES:
        return True
    kinds = (getattr(error, "type", None), getattr(error, "code", None))
    return any(
        isinstance(kind, str) and spent in kind for kind in kinds for spent in _SPENT
    )


# When the time limit of the model calls under way ends, by `time.monotonic`.
_deadline: ContextVar[float | None] = ContextVar("deadline", default=None)
_retry_count: ContextVar[RetryCount | None] = ContextVar("retry_count", default=None)


class OutOfTimeError(Exception):
    """A model call reached the end of the time `time_limit` gave it."""


@contextmanager
def time_limit(seconds: int) -> Iterator[None]:
    """Stop the model calls made in the block once `seconds` have passed."""
    token = _deadline.set(time.monotonic() + seconds)
    try:
        yield
    finally:
        _deadline.reset(token)


@dataclass
class RetryCount:
    """How many requests were tried again within `counting_retries`."""

    retries: int = 0


@contextmanager
def counting_retries() -> Iterator[RetryCount]:
    """Count the retries of the model calls made in the block."""
    count = RetryCount()
    token = _retry_count.set(count)
    try:
        yield count
    finally:
        _retry_count.reset(token)


def check_time() -> None:
    """Raise `OutOfTimeError` once the time of `time_limit` is up."""
    deadline = _deadline.get()
    if deadline is not None and time.monotonic() > deadline:
        raise OutOfTimeError


class _TimedStream(httpx2.SyncByteStream):
    """A response body that ends at the time limit, between any two reads.

    The clients drop events that carry no answer, such as Anthropic's pings,
    so a server sending only those never trips the request's timeout and
    never reaches a callback; its bytes still pass here.
    """

    def __init__(self, stream: httpx2.SyncByteStream | httpx.SyncByteStream) -> None:
        self._stream = stream

    def __iter__(self) -> Iterator[bytes]:
        for part in self._stream:
            check_time()
            yield part

    def close(self) -> None:
        self._stream.close()


class _TimedHttpxStream(_TimedStream, httpx.SyncByteStream):
    """`_TimedStream` for the Gemini client, which reads through httpx."""


def _timed(response: httpx2.Response | httpx.Response) -> None:
    stream = response.stream
    if isinstance(response, httpx2.Response):
        if isinstance(stream, httpx2.SyncByteStream):
            response.stream = _TimedStream(stream)
    elif isinstance(stream, httpx.SyncByteStream):
        response.stream = _TimedHttpxStream(stream)


def _with_retries(
    stream: Callable[[], Iterator[ChatGenerationChunk]], retries: int, label: str
) -> Iterator[ChatGenerationChunk]:
    """Stream an answer, retrying a busy provider until its first chunk.

    A failure after the first chunk is raised, since a retry would repeat what
    was already streamed. A read that times out while the answer streams is
    raised as `ModelTimeoutError`, as one before it is: the Anthropic and Gemini
    clients leave it as it comes from the network. A refusal for lack of credit
    carries `label`, the model refused, for `spent_model`.
    """
    try:
        yield from _retried(stream, retries)
    except _TIMEOUTS as error:
        raise ModelTimeoutError(str(error)) from error
    except Exception as error:
        if is_out_of_credit(error):
            setattr(error, _SPENT_MODEL, label)
        raise


def spent_model(error: BaseException) -> str | None:
    """The label of the model whose provider refused `error` for lack of credit,
    or None when no model call raised it."""
    return getattr(error, _SPENT_MODEL, None)


def _retried(
    stream: Callable[[], Iterator[ChatGenerationChunk]], retries: int
) -> Iterator[ChatGenerationChunk]:
    for retry in range(1, retries + 1):
        chunks = stream()
        try:
            first = next(chunks)
        except StopIteration:
            return
        except _RETRYABLE as error:
            if is_out_of_credit(error):
                raise
            delay = retry_delay(retry, error)
            logger.debug(
                "model: %s; retry %d of %d in %ds", error, retry, retries, delay
            )
            if (count := _retry_count.get()) is not None:
                count.retries += 1
            time.sleep(delay)
            continue
        yield first
        yield from chunks
        return
    yield from stream()


class _RetryingChatOpenAI(ChatOpenAI):
    retries: int = 0
    wonka_label: str = ""

    def _convert_chunk_to_generation_chunk(
        self,
        chunk: dict,
        default_chunk_class: type,
        base_generation_info: dict | None,
    ) -> ChatGenerationChunk | None:
        """Keep what a server adds to a tool call, and its reasoning details.

        The client drops both. Gemini puts its thought signature in a tool
        call and refuses a later request that does not send it back;
        OpenRouter asks for the reasoning details back.
        """
        generation = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )
        if not generation:
            return generation
        extras = {
            call["id"]: call["extra_content"]
            for choice in chunk.get("choices") or []
            for call in (choice.get("delta") or {}).get("tool_calls") or []
            if call.get("id") and call.get("extra_content")
        }
        if extras:
            generation.message.additional_kwargs[_TOOL_CALL_EXTRAS] = extras
        if fragments := reasoning_details.wrapped(chunk):
            generation.message.additional_kwargs[reasoning_details.FRAGMENTS] = (
                fragments
            )
        return generation

    def _get_request_payload(
        self,
        input_: LanguageModelInput,
        *,
        stop: list[str] | None = None,
        **kwargs: Any,
    ) -> dict:
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        messages = self._convert_input(input_).to_messages()
        extras: dict[str, Any] = {}
        for message in messages:
            extras |= message.additional_kwargs.get(_TOOL_CALL_EXTRAS, {})
        # The Chat Completions payload holds one entry per message, in order.
        for message, sent in zip(messages, payload.get("messages", []), strict=False):
            if fragments := message.additional_kwargs.get(reasoning_details.FRAGMENTS):
                sent["reasoning_details"] = reasoning_details.joined(fragments)
            for call in sent.get("tool_calls", []):
                if call["id"] in extras:
                    call["extra_content"] = extras[call["id"]]
        return payload

    def _stream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> Iterator[ChatGenerationChunk]:
        stream = functools.partial(super()._stream, messages, *args, **kwargs)
        return _said_once(_with_retries(stream, self.retries, self.wonka_label))


def _said_once(chunks: Iterator[ChatGenerationChunk]) -> Iterator[ChatGenerationChunk]:
    """Keep only the first of each text the chunks give, such as the model's name.

    OpenRouter repeats `finish_reason` on its last chunk, so the client gives
    the finish reason and the model's name twice, and joining the chunks joins
    the texts: `lengthlength` hides a cut-off answer.
    """
    said: set[str] = set()
    for chunk in chunks:
        if info := chunk.generation_info:
            kept = {
                key: value
                for key, value in info.items()
                if not isinstance(value, str) or key not in said
            }
            said.update(key for key, value in info.items() if isinstance(value, str))
            chunk.generation_info = kept or None
        yield chunk


class _RetryingChatAnthropic(ChatAnthropic):
    retries: int = 0
    wonka_label: str = ""

    @cached_property
    def _client(self) -> anthropic.Client:
        # LangChain builds the HTTP client itself, taking none in.
        client = super()._client
        client._client.event_hooks["response"].append(_timed)
        return client

    def _stream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> Iterator[ChatGenerationChunk]:
        stream = functools.partial(super()._stream, messages, *args, **kwargs)
        return _with_retries(stream, self.retries, self.wonka_label)


class _RetryingChatGoogleGenerativeAI(ChatGoogleGenerativeAI):
    # Not `retries`, which the client takes as another name for `max_retries`.
    wonka_retries: int = 0
    wonka_label: str = ""

    def _stream(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> Iterator[ChatGenerationChunk]:
        stream = functools.partial(super()._stream, messages, *args, **kwargs)
        return _with_retries(stream, self.wonka_retries, self.wonka_label)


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
                    wonka_label=settings.label,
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
                    wonka_label=settings.label,
                    model=settings.model,
                    api_key=SecretStr(api_key),
                    base_url=provider.base_url,
                    reasoning_effort=effort,
                    # Sent as max_output_tokens on the Responses API.
                    max_completion_tokens=settings.max_output_tokens,
                    timeout=settings.timeout,
                    max_retries=0,
                    http_client=openai.DefaultHttpxClient(
                        event_hooks={"response": [_timed]}
                    ),
                    use_responses_api=provider.api == "openai-responses",
                    streaming=True,
                    stream_usage=True,
                )
            case "gemini":
                return _RetryingChatGoogleGenerativeAI(
                    wonka_retries=settings.max_retries,
                    wonka_label=settings.label,
                    model=settings.model,
                    api_key=SecretStr(api_key),
                    # The client's fields go by these other names here.
                    client_options=provider.base_url,
                    thinking_level=cast(GeminiEffort | None, effort),
                    max_tokens=settings.max_output_tokens,
                    request_timeout=settings.timeout,
                    # Its own retries; the SDK reads 0 as its default, so 1 is
                    # one try and no retry.
                    retries=1,
                    client_args={"event_hooks": {"response": [_timed]}},
                    streaming=True,
                )
            case api:
                raise ValueError(f"Unsupported model API: {api}")

"""The chat models built from a model's settings, and the SDKs they need."""

from __future__ import annotations

import functools
import json
import logging
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cached_property
from http import HTTPStatus
from typing import Any, Literal, cast

import anthropic
import httpx
import httpx2
import openai
from langchain_anthropic import ChatAnthropic
from langchain_anthropic.chat_models import AnthropicInvalidRequestError
from langchain_core.exceptions import (
    IncompleteStreamError,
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
from wonka.providers import ModelSettings
from wonka.redact import log_tail
from wonka.retry import backoff

AnthropicEffort = Literal["low", "medium", "high", "xhigh", "max"]
GeminiEffort = Literal["minimal", "low", "medium", "high"]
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
# The type OpenAI gives an error that a retry would meet again.
_REFUSED_TYPE = "invalid_request_error"
# The first number past the HTTP error statuses.
_AFTER_STATUSES = 600
# What tells one error sent in a stream from another. The rest of its body may
# quote the request, so it stays out of the log.
_LOGGED_ERROR_FIELDS = ("code", "type", "message")
_LOGGED_METADATA_FIELDS = ("error_type", "provider_code")
# The attribute an out-of-credit error carries the refused model's label in.
_SPENT_MODEL = "wonka_spent_model"
FIRST_RETRY_DELAY = 5
MAX_RETRY_DELAY = 60
logger = logging.getLogger(__name__)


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

    A stream that breaks mid-answer raises the network's errors as they come, or
    `IncompleteStreamError` when it just stops.
    """
    passing = (
        *_RETRYABLE,
        IncompleteStreamError,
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
    keeps the status only on the error it raised from. An error sent in a stream
    names the 402 or 1113 in its own code.
    """
    if HTTPStatus.PAYMENT_REQUIRED in (
        getattr(error, "status_code", None),
        getattr(error.__cause__, "code", None),
        _in_stream_status(error),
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
    if kinds[1] in _SPENT_CODES:
        return True
    return any(
        isinstance(kind, str) and spent in kind for kind in kinds for spent in _SPENT
    )


def _in_stream_status(error: BaseException) -> int | None:
    """The HTTP status an error sent in a stream names as its code, if any.

    OpenRouter puts it there, and the OpenAI client gives it as text.
    """
    # The client raises `APIError` itself, not a subclass, only for these.
    if type(error) is not openai.APIError:
        return None
    code = error.code or ""
    if not code.isdecimal():
        return None
    status = int(code)
    is_error = HTTPStatus.BAD_REQUEST <= status < _AFTER_STATUSES
    return status if is_error else None


def _log_in_stream(error: openai.APIError, label: str, began: bool) -> None:
    """Log what identifies an error sent in a stream, which a traceback leaves out."""
    body = error.body if isinstance(error.body, dict) else {"message": error.message}
    metadata = body.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    said = {key: body[key] for key in _LOGGED_ERROR_FIELDS if key in body} | {
        key: metadata[key] for key in _LOGGED_METADATA_FIELDS if key in metadata
    }
    logger.warning(
        "model: %s sent an error %s its answer began: %s",
        label,
        "after" if began else "before",
        log_tail(json.dumps(said)),
    )


def _raising_outages(
    chunks: Iterator[ChatGenerationChunk], label: str
) -> Iterator[ChatGenerationChunk]:
    """Raise an outage or rate limit sent in the stream as LangChain's own error.

    LangChain does so only for the code `server_error`. An error that names no
    status counts as an outage, since the provider had accepted the request.
    """
    began = False
    try:
        for chunk in chunks:
            began = True
            yield chunk
    except openai.APIError as error:
        if type(error) is not openai.APIError:
            raise
        _log_in_stream(error, label, began)
        if is_out_of_credit(error) or error.type == _REFUSED_TYPE:
            raise
        status = _in_stream_status(error)
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            raise ModelRateLimitError(error.message) from error
        if (
            status is None
            or status == HTTPStatus.REQUEST_TIMEOUT
            or status >= HTTPStatus.INTERNAL_SERVER_ERROR
        ):
            raise ModelAPIError(error.message) from error
        raise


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
        answer = functools.partial(super()._stream, messages, *args, **kwargs)
        return _said_once(
            _with_retries(
                lambda: _raising_outages(answer(), self.wonka_label),
                self.retries,
                self.wonka_label,
            )
        )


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
                model = _RetryingChatOpenAI(
                    retries=settings.max_retries,
                    wonka_label=settings.label,
                    model=settings.model,
                    api_key=SecretStr(api_key),
                    base_url=provider.base_url,
                    reasoning_effort=effort,
                    timeout=settings.timeout,
                    max_retries=0,
                    http_client=openai.DefaultHttpxClient(
                        event_hooks={"response": [_timed]}
                    ),
                    use_responses_api=provider.api == "openai-responses",
                    streaming=True,
                    stream_usage=True,
                )
                # Sent as max_output_tokens on the Responses API. Set here, as type
                # checkers disagree on the constructor's name for it.
                model.max_tokens = settings.max_output_tokens
                return model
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

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import openai
import pytest
from google.genai import errors as genai_errors
from langchain_anthropic import ChatAnthropic
from langchain_anthropic.chat_models import AnthropicRateLimitError
from langchain_core.exceptions import (
    IncompleteStreamError,
    ModelAPIError,
    ModelConnectionError,
    ModelRateLimitError,
    ModelTimeoutError,
)
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError
from langchain_openai import ChatOpenAI

from wonka import agent, model_errors, models, providers, retry
from wonka.apply.work import failed_outcome
from wonka.providers import ModelSettings, Provider
from wonka.workspace.log import OUT_OF_CREDIT, UNAVAILABLE

MOONSHOT = providers.builtin_providers()["moonshot"]


ANTHROPIC = providers.builtin_providers()["anthropic"]


GEMINI = providers.builtin_providers()["gemini"]


CLIENTS = [
    (MOONSHOT, ChatOpenAI),
    (ANTHROPIC, ChatAnthropic),
    (GEMINI, ChatGoogleGenerativeAI),
]


class RetryAfterError(ModelRateLimitError):
    response = SimpleNamespace(headers={"retry-after": "7"})


class MoonshotCreditError(ModelRateLimitError):
    type = "exceeded_current_quota_error"
    code = None


class OpenAIQuotaError(ModelRateLimitError):
    type = "insufficient_quota"
    code = "insufficient_quota"


def _gemini_error(code: int, message: str) -> ChatGoogleGenerativeAIError:
    """The error the Gemini client raises, from the SDK's, for a status."""
    status = genai_errors.ClientError(
        code, {"error": {"code": code, "message": message, "status": "X"}}
    )
    error = ChatGoogleGenerativeAIError(message)
    error.__cause__ = status
    return error


def _glm_rate_limit(code: str, message: str) -> AnthropicRateLimitError:
    """The 429 the Anthropic client raises for GLM, whose body names an error code."""
    body = {
        "type": "error",
        "error": {"type": "rate_limit_error", "code": code, "message": message},
    }
    return AnthropicRateLimitError(
        f"Error code: 429 - {body}",
        response=httpx2.Response(429, request=httpx2.Request("POST", "https://a")),
        body=body,
    )


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the waits between retries instead of waiting."""
    waited: list[float] = []
    monkeypatch.setattr(models.time, "sleep", waited.append)
    monkeypatch.setattr(retry.random, "uniform", lambda low, high: high)
    monkeypatch.setenv("MOONSHOT_API_KEY", "moonshot-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    return waited


def fail_then_answer(
    monkeypatch: pytest.MonkeyPatch, client: type, errors: list[Exception]
) -> list[int]:
    """Make the client's requests raise `errors` in turn, then answer "Done."."""
    calls: list[int] = []

    def stream(
        self: object, messages: object, *args: object, **kwargs: object
    ) -> Iterator[ChatGenerationChunk]:
        calls.append(1)
        if len(calls) <= len(errors):
            raise errors[len(calls) - 1]
        # Gemini's client refuses a stream that ends without a finish reason.
        yield ChatGenerationChunk(
            message=AIMessageChunk(
                content="Done.", response_metadata={"finish_reason": "stop"}
            )
        )

    monkeypatch.setattr(client, "_stream", stream)
    return calls


@pytest.mark.parametrize(("provider", "client"), CLIENTS)
def test_a_busy_provider_is_retried_with_a_growing_wait(
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    provider: Provider,
    client: type,
) -> None:
    calls = fail_then_answer(
        monkeypatch,
        client,
        [ModelRateLimitError("engine overloaded"), ModelAPIError("bad gateway")],
    )
    caplog.set_level(logging.DEBUG, logger="wonka")
    model = models.ModelFactory.create(ModelSettings(provider, "m", None, 60, 20, 3))

    assert model.invoke("hi").text == "Done."
    assert len(calls) == 3
    assert sleeps == [5, 10]
    assert caplog.messages == [
        "model: engine overloaded; retry 1 of 3 in 5s",
        "model: bad gateway; retry 2 of 3 in 10s",
    ]


def test_the_last_failure_is_raised_once_the_retries_are_spent(
    sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = fail_then_answer(
        monkeypatch, ChatOpenAI, [ModelRateLimitError("engine overloaded")] * 3
    )
    model = models.ModelFactory.create(ModelSettings(MOONSHOT, "m", None, 60, 20, 2))

    with pytest.raises(ModelRateLimitError, match="engine overloaded"):
        model.invoke("hi")

    assert len(calls) == 3
    assert sleeps == [5, 10]


@pytest.mark.parametrize(
    ("retries", "error"),
    [
        (0, ModelRateLimitError("engine overloaded")),
        (5, MoonshotCreditError("Your credit balance is running low")),
        (5, OpenAIQuotaError("You exceeded your current quota")),
    ],
    ids=["no retries", "spent credit", "spent quota"],
)
def test_no_retry_without_retries_or_on_a_spent_quota(
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    retries: int,
    error: Exception,
) -> None:
    calls = fail_then_answer(monkeypatch, ChatOpenAI, [error])
    model = models.ModelFactory.create(
        ModelSettings(MOONSHOT, "m", None, 60, 20, retries)
    )

    with pytest.raises(type(error)):
        model.invoke("hi")

    assert len(calls) == 1
    assert sleeps == []


@pytest.mark.parametrize(
    "error",
    [ModelTimeoutError("slow"), ModelConnectionError("no route")],
    ids=["timeout", "connection"],
)
def test_a_request_that_got_no_answer_is_retried(
    sleeps: list[float], monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    calls = fail_then_answer(monkeypatch, ChatOpenAI, [error])
    model = models.ModelFactory.create(ModelSettings(MOONSHOT, "m", None, 60, 20, 3))

    assert model.invoke("hi").text == "Done."
    assert len(calls) == 2
    assert sleeps == [5]


@pytest.mark.parametrize(
    ("error", "unavailable"),
    [
        (ModelTimeoutError("slow"), True),
        (ModelConnectionError("no route"), True),
        (ModelAPIError("bad gateway"), True),
        (TimeoutError("The read operation timed out"), True),
        (IncompleteStreamError(), True),
        (ValueError("a bug"), False),
    ],
)
def test_only_a_failure_that_may_pass_makes_a_provider_unavailable(
    error: Exception, unavailable: bool
) -> None:
    assert models.is_unavailable(error) is unavailable


def test_a_spent_account_s_refusal_names_the_model_that_ran_out(
    sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_then_answer(monkeypatch, ChatOpenAI, [OpenAIQuotaError("quota")])
    model = models.ModelFactory.create(ModelSettings(MOONSHOT, "m", None, 60, 20, 3))

    with pytest.raises(OpenAIQuotaError) as raised:
        model.invoke("hi")

    assert models.spent_model(raised.value) == "moonshot:m"
    assert models.spent_model(OpenAIQuotaError("quota")) is None


@pytest.mark.parametrize(
    "error",
    [
        openai.APIStatusError(
            "Insufficient Balance",
            response=httpx2.Response(402, request=httpx2.Request("POST", "https://a")),
            body=None,
        ),
        MoonshotCreditError("Your credit balance is running low"),
        OpenAIQuotaError("You exceeded your current quota"),
        anthropic.BadRequestError(
            "Your credit balance is too low",
            response=httpx2.Response(400, request=httpx2.Request("POST", "https://a")),
            body=None,
        ),
        _gemini_error(402, "Your prepayment credits are depleted."),
        _glm_rate_limit("1113", "[1113][Insufficient balance or no resource package.]"),
    ],
    ids=["deepseek", "moonshot", "openai", "anthropic", "gemini", "glm"],
)
def test_each_provider_s_spent_account_is_out_of_credit(error: Exception) -> None:
    assert models.is_out_of_credit(error)
    assert not models.is_unavailable(error)


def test_a_rate_limit_or_other_bad_request_is_not_out_of_credit() -> None:
    assert not models.is_out_of_credit(ModelRateLimitError("engine overloaded"))
    concurrency = _glm_rate_limit("1302", "[1302][Rate limit reached for requests]")
    assert not models.is_out_of_credit(concurrency)
    assert models.is_unavailable(concurrency)
    assert not models.is_out_of_credit(_gemini_error(400, "bad request"))
    assert not models.is_out_of_credit(
        anthropic.BadRequestError(
            "messages: too long",
            response=httpx2.Response(400, request=httpx2.Request("POST", "https://a")),
            body=None,
        )
    )


def test_a_failure_after_the_answer_began_is_not_retried(
    sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def stream(
        self: object, messages: object, *args: object, **kwargs: object
    ) -> Iterator[ChatGenerationChunk]:
        calls.append(1)
        yield ChatGenerationChunk(message=AIMessageChunk(content="Do"))
        raise ModelAPIError("connection reset")

    monkeypatch.setattr(ChatOpenAI, "_stream", stream)
    model = models.ModelFactory.create(ModelSettings(MOONSHOT, "m", None, 60, 20, 3))

    with pytest.raises(ModelAPIError, match="connection reset"):
        model.invoke("hi")

    assert len(calls) == 1
    assert sleeps == []


def serve_events(monkeypatch: pytest.MonkeyPatch, *events: dict) -> list[int]:
    """Answer the OpenAI client's requests with HTTP 200 and a stream of `events`."""
    calls: list[int] = []
    body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)

    def answer(request: httpx2.Request) -> httpx2.Response:
        calls.append(1)
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, text=body
        )

    def client(**options: Any) -> httpx2.Client:
        return httpx2.Client(transport=httpx2.MockTransport(answer), **options)

    monkeypatch.setattr(models.openai, "DefaultHttpxClient", client)
    return calls


def _in_stream_failure(error: dict) -> Exception:
    """What a model raises for `error`, sent in a stream, after two retries."""
    model = models.ModelFactory.create(ModelSettings(MOONSHOT, "m", None, 60, 20, 2))
    with pytest.raises(Exception, match=error["message"]) as raised:
        model.invoke("hi")
    return raised.value


@pytest.mark.parametrize(
    ("error", "said"),
    [
        ({"code": 502, "message": "Upstream error"}, "is unavailable"),
        ({"code": 408, "message": "Timed out"}, "is unavailable"),
        ({"message": "Connection closed"}, "is unavailable"),
        ({"code": "overloaded", "message": "Overloaded"}, "is unavailable"),
        ({"code": 429, "message": "Rate limit exceeded"}, "Check rate limits"),
    ],
    ids=["502", "408", "no code", "named code", "429"],
)
def test_an_outage_reported_in_the_stream_is_retried(
    sleeps: list[float], monkeypatch: pytest.MonkeyPatch, error: dict, said: str
) -> None:
    calls = serve_events(monkeypatch, {"choices": [], "error": error})

    raised = _in_stream_failure(error)

    assert len(calls) == 3
    assert sleeps == [5, 10]
    assert failed_outcome(raised) == UNAVAILABLE
    assert said in (model_errors.message(raised) or "")


def test_an_outage_reported_after_the_answer_began_is_not_retried(
    sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    error = {"code": 502, "message": "Upstream error"}
    began = {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "Do"}}]}
    calls = serve_events(monkeypatch, began, {"choices": [], "error": error})

    raised = _in_stream_failure(error)

    assert len(calls) == 1
    assert sleeps == []
    assert failed_outcome(raised) == UNAVAILABLE


@pytest.mark.parametrize(
    "error",
    [
        {"code": 402, "message": "Insufficient credits"},
        {"code": "1113", "message": "Insufficient balance"},
        {"code": 429, "type": "insufficient_quota", "message": "Quota exceeded"},
    ],
    ids=["402", "glm", "quota"],
)
def test_a_spent_account_reported_in_the_stream_is_out_of_credit(
    sleeps: list[float], monkeypatch: pytest.MonkeyPatch, error: dict
) -> None:
    calls = serve_events(monkeypatch, {"choices": [], "error": error})

    raised = _in_stream_failure(error)

    assert len(calls) == 1
    assert failed_outcome(raised) == OUT_OF_CREDIT
    assert models.spent_model(raised) == "moonshot:m"
    assert "out of credit" in (model_errors.message(raised) or "")


@pytest.mark.parametrize(
    "error",
    [
        {"code": 400, "message": "Bad request"},
        {"type": "invalid_request_error", "message": "Bad request"},
    ],
    ids=["400", "named type"],
)
def test_a_refusal_reported_in_the_stream_is_not_an_outage(
    sleeps: list[float], monkeypatch: pytest.MonkeyPatch, error: dict
) -> None:
    calls = serve_events(monkeypatch, {"choices": [], "error": error})

    raised = _in_stream_failure(error)

    assert len(calls) == 1
    assert failed_outcome(raised) == "error"
    assert "rejected the request: Bad request" in (model_errors.message(raised) or "")


@pytest.mark.parametrize("began", [False, True])
def test_an_error_sent_in_the_stream_is_logged_with_what_identifies_it(
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    began: bool,
) -> None:
    error = {
        "code": 400,
        "message": "Upstream\nerror",
        "metadata": {
            "error_type": "provider_unavailable",
            "provider_code": "busy",
            "raw": "the prompt",
        },
    }
    answer = {"choices": [{"index": 0, "delta": {"role": "assistant", "content": "D"}}]}
    events = [answer] if began else []
    serve_events(monkeypatch, *events, {"choices": [], "error": error})
    caplog.set_level(logging.WARNING, logger="wonka")

    _in_stream_failure(error)

    when = "after" if began else "before"
    assert caplog.messages == [
        f"model: moonshot:m sent an error {when} its answer began: "
        '{"code": 400, "message": "Upstream\\nerror", '
        '"error_type": "provider_unavailable", "provider_code": "busy"}'
    ]


def test_the_wait_doubles_up_to_a_minute_unless_the_provider_names_one(
    sleeps: list[float],
) -> None:
    busy = ModelRateLimitError("engine overloaded")

    assert [models.retry_delay(retry, busy) for retry in range(1, 7)] == [
        5,
        10,
        20,
        40,
        60,
        60,
    ]
    assert models.retry_delay(3, RetryAfterError("busy")) == 7


def _run_agent_on(settings_: ModelSettings) -> list[agent.AgentProgress]:
    """Run a real agent on a real client; return its progress, even if it fails."""
    seen: list[agent.AgentProgress] = []
    with contextlib.suppress(ModelAPIError):
        agent.run_agent(
            name="test",
            model=models.ModelFactory.create(settings_),
            system_prompt="Do the work.",
            tools=[],
            request="Do it.",
            max_steps=5,
            max_seconds=60,
            on_progress=seen.append,
        )
    return seen


@pytest.mark.parametrize(("provider", "client"), CLIENTS)
def test_an_agent_counts_retries_and_records_a_retried_request_once(
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    provider: Provider,
    client: type,
) -> None:
    fail_then_answer(
        monkeypatch,
        client,
        [ModelRateLimitError("engine overloaded"), ModelAPIError("bad gateway")],
    )

    seen = _run_agent_on(ModelSettings(provider, "m", None, 60, 20, 3))

    assert seen[-1].retries == 2
    (request,) = seen[-1].requests
    assert "failed" not in request


@pytest.mark.parametrize(("provider", "client"), CLIENTS)
def test_an_agent_records_a_request_that_fails_after_its_retries(
    sleeps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    provider: Provider,
    client: type,
) -> None:
    fail_then_answer(monkeypatch, client, [ModelAPIError("bad gateway")] * 2)

    seen = _run_agent_on(ModelSettings(provider, "m", None, 60, 20, 1))

    assert seen[-1].retries == 1
    (request,) = seen[-1].requests
    assert request["failed"] == "ModelAPIError"

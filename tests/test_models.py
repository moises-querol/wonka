from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, cast

import anthropic
import httpx2
import openai
import pytest
from google.genai import errors as genai_errors
from helpers import configure, write_profiles
from langchain_anthropic import ChatAnthropic
from langchain_anthropic.chat_models import AnthropicRateLimitError
from langchain_core.callbacks.usage import get_usage_metadata_callback
from langchain_core.exceptions import (
    ModelAPIError,
    ModelConnectionError,
    ModelRateLimitError,
    ModelTimeoutError,
)
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    HumanMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGenerationChunk
from langchain_core.tools import tool
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from wonka import agent, models, retry, settings
from wonka.agent import TimeLimitError
from wonka.models import ModelSettings, Provider


def describe(model: BaseChatModel) -> dict[str, Any]:
    """Read back what a real chat model client was configured with."""
    if isinstance(model, ChatAnthropic):
        return {
            "client": "anthropic",
            "model": model.model,
            "api_key": model.anthropic_api_key.get_secret_value(),
            "base_url": model.anthropic_api_url,
            "reasoning_effort": model.reasoning_effort,
            "timeout": model.default_request_timeout,
            "max_retries": model.max_retries,
            "streaming": (model.streaming, model.stream_usage),
        }
    if isinstance(model, ChatGoogleGenerativeAI):
        assert model.google_api_key is not None
        return {
            "client": "gemini",
            "model": model.model,
            "api_key": model.google_api_key.get_secret_value(),
            "base_url": model.base_url,
            "reasoning_effort": model.reasoning_effort,
            "timeout": model.timeout,
            "max_retries": model.max_retries,
            "streaming": model.streaming,
        }
    assert isinstance(model, ChatOpenAI)
    assert isinstance(model.openai_api_key, SecretStr)
    return {
        "client": "openai",
        "model": model.model_name,
        "api_key": model.openai_api_key.get_secret_value(),
        "base_url": model.openai_api_base,
        "reasoning_effort": model.reasoning_effort,
        "timeout": model.request_timeout,
        "max_retries": model.max_retries,
        "use_responses_api": model.use_responses_api,
        "streaming": (model.streaming, model.stream_usage),
    }


def create() -> dict[str, Any]:
    return describe(
        models.ModelFactory.create(settings.model_settings(["plan"])["plan"])
    )


def test_without_a_config_file_names_pick_their_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WONKA_CONFIG")
    monkeypatch.setenv("HOME", "/nonexistent")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    monkeypatch.setenv("MIMO_API_KEY", "mimo-key")
    monkeypatch.setenv("MOONSHOT_API_KEY", "moonshot-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-key")
    monkeypatch.setenv("QWEN_API_KEY", "qwen-key")
    monkeypatch.setenv("ZAI_API_KEY", "zai-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "openrouter-key")
    openai = {
        "client": "openai",
        "api_key": "test-key",
        "base_url": None,
        "reasoning_effort": "medium",
        "timeout": 120,
        "max_retries": 0,
        "use_responses_api": True,
        "streaming": (True, True),
    }
    expected = {
        "gpt-5.6-Terra": {**openai, "model": "gpt-5.6-Terra"},
        "ft:gpt-4o:acme::abc": {**openai, "model": "ft:gpt-4o:acme::abc"},
        "claude-sonnet-4-5": {
            "client": "anthropic",
            "model": "claude-sonnet-4-5",
            "api_key": "anthropic-key",
            "base_url": "https://api.anthropic.com",
            "reasoning_effort": "medium",
            "timeout": 120,
            "max_retries": 0,
            "streaming": (True, True),
        },
        "gemini-3.8-flash": {
            "client": "gemini",
            "model": "gemini-3.8-flash",
            "api_key": "gemini-key",
            "base_url": None,
            "reasoning_effort": "medium",
            "timeout": 120,
            # One try: Wonka retries, and the SDK reads 0 as its own default.
            "max_retries": 1,
            "streaming": True,
        },
        "mimo-v2.6-pro": {
            **openai,
            "model": "mimo-v2.6-pro",
            "api_key": "mimo-key",
            "base_url": "https://api.xiaomimimo.com/v1",
        },
        "kimi-k2.6": {
            **openai,
            "model": "kimi-k2.6",
            "api_key": "moonshot-key",
            "base_url": "https://api.moonshot.ai/v1",
            "reasoning_effort": "high",
            "use_responses_api": False,
        },
        "moonshot-v1-128k": {
            **openai,
            "model": "moonshot-v1-128k",
            "api_key": "moonshot-key",
            "base_url": "https://api.moonshot.ai/v1",
            "reasoning_effort": "high",
            "use_responses_api": False,
        },
        "deepseek-v4-pro": {
            "client": "anthropic",
            "model": "deepseek-v4-pro",
            "api_key": "deepseek-key",
            "base_url": "https://api.deepseek.com/anthropic",
            "reasoning_effort": "high",
            "timeout": 120,
            "max_retries": 0,
            "streaming": (True, True),
        },
        "qwen3.7-plus": {
            "client": "anthropic",
            "model": "qwen3.7-plus",
            "api_key": "qwen-key",
            "base_url": "https://ap-southeast-1.maas.qwencloudapi.com/apps/anthropic",
            "reasoning_effort": "medium",
            "timeout": 120,
            "max_retries": 0,
            "streaming": (True, True),
        },
        "glm-5.3": {
            "client": "anthropic",
            "model": "glm-5.3",
            "api_key": "zai-key",
            "base_url": "https://api.z.ai/api/anthropic",
            "reasoning_effort": "high",
            "timeout": 120,
            "max_retries": 0,
            "streaming": (True, True),
        },
        "openrouter:anthropic/claude-sonnet-5.5": {
            **openai,
            "model": "anthropic/claude-sonnet-5.5",
            "api_key": "openrouter-key",
            "base_url": "https://openrouter.ai/api/v1",
            "use_responses_api": False,
        },
        "ollama:qwen3:8b": {
            **openai,
            "model": "qwen3:8b",
            "api_key": "no-key",
            "base_url": "http://localhost:11434/v1",
            "use_responses_api": False,
        },
    }
    for name, configured in expected.items():
        monkeypatch.setenv("WONKA_MODEL", name)
        assert create() == configured, name


def test_gemini_on_its_openai_api_gets_its_thought_signature_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    provider = Provider(
        "gemini-openai",
        "openai-chat",
        base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        api_key_env="GEMINI_API_KEY",
    )
    model = models.ModelFactory.create(
        ModelSettings(provider, "gemini-3.8-flash", "medium", 120, 20)
    )
    assert isinstance(model, ChatOpenAI)
    signed = {"google": {"thought_signature": "signature"}}
    call = {
        "index": 0,
        "id": "c1",
        "type": "function",
        "function": {"name": "read_file", "arguments": '{"path": "app.py"}'},
        "extra_content": signed,
    }
    unsigned = {**call, "index": 1, "id": "c2"}
    del unsigned["extra_content"]
    chunk = {
        "choices": [{"delta": {"role": "assistant", "tool_calls": [call, unsigned]}}]
    }

    generation = model._convert_chunk_to_generation_chunk(chunk, AIMessageChunk, None)
    assert generation is not None
    payload = model._get_request_payload(
        [
            HumanMessage("Plan it."),
            generation.message,
            ToolMessage("VALUE = 1", tool_call_id="c1"),
            ToolMessage("VALUE = 1", tool_call_id="c2"),
        ]
    )

    first, second = payload["messages"][1]["tool_calls"]
    assert first["extra_content"] == signed
    assert "extra_content" not in second


def test_openrouter_gets_its_streamed_reasoning_details_back_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "openrouter-key")
    model = models.ModelFactory.create(
        ModelSettings(
            models.builtin_providers()["openrouter"],
            "anthropic/claude-sonnet-5.5",
            "xhigh",
            120,
            20,
        )
    )
    assert isinstance(model, ChatOpenAI)
    text = {"type": "reasoning.text", "index": 0, "format": "anthropic-claude-v1"}
    encrypted = {"type": "reasoning.encrypted", "index": 1, "data": "x"}
    deltas = [
        {"reasoning_details": [{**text, "text": "Read "}]},
        {"reasoning_details": [{**text, "text": "it first."}]},
        {"reasoning_details": [{**text, "text": "", "signature": "sig"}]},
        {"reasoning_details": [encrypted]},
        {
            "tool_calls": [
                {
                    "index": 0,
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": "{}"},
                }
            ]
        },
    ]
    chunks = [
        model._convert_chunk_to_generation_chunk(
            {"choices": [{"delta": {"role": "assistant", **delta}}]},
            AIMessageChunk,
            None,
        )
        for delta in deltas
    ]
    turn = chunks[0].message  # type: ignore[union-attr]
    for chunk in chunks[1:]:
        turn += chunk.message  # type: ignore[union-attr]

    payload = model._get_request_payload(
        [HumanMessage("Plan it."), turn, ToolMessage("VALUE = 1", tool_call_id="c1")]
    )

    assert payload["reasoning_effort"] == "xhigh"
    assert "reasoning_details" not in payload["messages"][0]
    assert payload["messages"][1]["reasoning_details"] == [
        {**text, "text": "Read it first.", "signature": "sig"},
        encrypted,
    ]


def test_openrouter_names_its_model_once_and_shows_a_cut_off_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "openrouter-key")
    name = "qwen/qwen3.8-27b"
    usage = {"prompt_tokens": 10, "completion_tokens": 8, "total_tokens": 18}
    # OpenRouter's stream: the last chunk repeats the finish reason, with usage.
    sent = [
        {"model": name, "choices": [{"delta": {"content": "Hi"}}]},
        {"model": name, "choices": [{"delta": {}, "finish_reason": "length"}]},
        {
            "model": name,
            "choices": [{"delta": {}, "finish_reason": "length"}],
            "usage": usage,
        },
    ]

    def stream(
        self: ChatOpenAI, messages: object, *args: object, **kwargs: object
    ) -> Iterator[ChatGenerationChunk]:
        for chunk in sent:
            converted = self._convert_chunk_to_generation_chunk(
                chunk, AIMessageChunk, None
            )
            assert converted
            yield converted

    monkeypatch.setattr(ChatOpenAI, "_stream", stream)
    model = models.ModelFactory.create(
        ModelSettings(models.builtin_providers()["openrouter"], name, "low", 60, 20)
    )

    with get_usage_metadata_callback() as counted:
        answer = model.invoke("Say hi")

    assert answer.response_metadata["model_name"] == name
    assert agent.cut_off(answer)
    assert list(counted.usage_metadata) == [name]


def test_deepseek_gets_its_reasoning_back_and_room_to_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-key")
    monkeypatch.setenv("WONKA_MODEL", "deepseek-v4-pro")
    model = models.ModelFactory.create(settings.model_settings(["plan"])["plan"])
    assert isinstance(model, ChatAnthropic)
    thinking = {"type": "thinking", "thinking": "Read it first.", "signature": "s"}
    path = {"path": "app.py"}
    turn = AIMessage(
        content=[
            thinking,
            {"type": "tool_use", "id": "t1", "name": "read_file", "input": path},
        ],
        tool_calls=[{"id": "t1", "name": "read_file", "args": path}],
    )

    payload = model._get_request_payload(
        [HumanMessage("Plan it."), turn, ToolMessage("VALUE = 1", tool_call_id="t1")]
    )

    assert payload["max_tokens"] == 65_536
    assert payload["messages"][1]["content"][0] == thinking


# A streamed answer as the Anthropic API words it: reasoning with no signature
# update, as Qwen Cloud's always-empty signature allows, then a tool call.
_THINKING_THEN_TOOL_CALL = (
    {
        "type": "message_start",
        "message": {
            "id": "m1",
            "type": "message",
            "role": "assistant",
            "model": "qwen3.8-max",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    },
    {
        "type": "content_block_start",
        "index": 0,
        "content_block": {"type": "thinking", "thinking": "", "signature": ""},
    },
    {
        "type": "content_block_delta",
        "index": 0,
        "delta": {"type": "thinking_delta", "thinking": "Read it first."},
    },
    {"type": "content_block_stop", "index": 0},
    {
        "type": "content_block_start",
        "index": 1,
        "content_block": {
            "type": "tool_use",
            "id": "t1",
            "name": "read_file",
            "input": {},
        },
    },
    {
        "type": "content_block_delta",
        "index": 1,
        "delta": {"type": "input_json_delta", "partial_json": '{"path": "app.py"}'},
    },
    {"type": "content_block_stop", "index": 1},
    {
        "type": "message_delta",
        "delta": {"stop_reason": "tool_use", "stop_sequence": None},
        "usage": {"output_tokens": 2},
    },
    {"type": "message_stop"},
)


class _ReasoningServer(ThreadingHTTPServer):
    """A model server that records each request and streams the same answer."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _ReasoningHandler)
        self.requests: list[dict[str, Any]] = []


class _ReasoningHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        cast(_ReasoningServer, self.server).requests.append(json.loads(body))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in _THINKING_THEN_TOOL_CALL:
            self.wfile.write(
                f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode()
            )

    def log_message(self, format: str, *args: Any) -> None:
        pass


@tool
def read_file(path: str) -> str:
    """Read a file."""
    return path


@pytest.mark.parametrize(
    ("provider", "key", "model_name"),
    [("qwen", "QWEN_API_KEY", "qwen3.8-max"), ("zai", "ZAI_API_KEY", "glm-5.3")],
)
def test_streamed_reasoning_goes_back_with_room_to_answer(
    monkeypatch: pytest.MonkeyPatch, provider: str, key: str, model_name: str
) -> None:
    server = _ReasoningServer()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address[:2]
    configure(f'[providers.{provider}]\nbase_url = "http://{host!s}:{port}"\n')
    monkeypatch.setenv(key, "key")
    monkeypatch.setenv("WONKA_MODEL", model_name)
    model = models.ModelFactory.create(
        settings.model_settings(["plan"])["plan"]
    ).bind_tools([read_file])
    question = HumanMessage("Plan it.")

    try:
        turn = model.invoke([question])
        model.invoke([question, turn, ToolMessage("VALUE = 1", tool_call_id="t1")])
    finally:
        server.shutdown()
        server.server_close()

    first, second = server.requests
    assert first["max_tokens"] == 65_536
    reasoning, call = second["messages"][1]["content"]
    assert (reasoning["type"], reasoning["thinking"]) == ("thinking", "Read it first.")
    assert (call["type"], call["id"]) == ("tool_use", "t1")


def test_ollama_honours_its_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    configure('[providers.ollama]\nbase_url = "http://gpu-box:11434/v1"\n')
    monkeypatch.setenv("WONKA_MODEL", "ollama:llama3.1")

    assert create()["base_url"] == "http://gpu-box:11434/v1"


def test_factory_leaves_out_a_reasoning_effort_of_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = Provider("box", "openai-chat", "http://box/v1", "BOX_API_KEY")
    monkeypatch.setenv("BOX_API_KEY", "box-key")

    model = models.ModelFactory.create(ModelSettings(provider, "qwen", None, 600, 20))

    assert describe(model) == {
        "client": "openai",
        "model": "qwen",
        "api_key": "box-key",
        "base_url": "http://box/v1",
        "reasoning_effort": None,
        "timeout": 600,
        "max_retries": 0,
        "use_responses_api": False,
        "streaming": (True, True),
    }
    assert isinstance(model, ChatOpenAI)
    assert "reasoning_effort" not in model._default_params


MOONSHOT = models.builtin_providers()["moonshot"]
ANTHROPIC = models.builtin_providers()["anthropic"]
GEMINI = models.builtin_providers()["gemini"]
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
        yield ChatGenerationChunk(message=AIMessageChunk(content="Done."))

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
        (OpenAIQuotaError("You exceeded your current quota"), False),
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


def test_an_agent_step_is_retried_too(
    sleeps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_then_answer(monkeypatch, ChatOpenAI, [ModelRateLimitError("overloaded")])

    report = agent.run_agent(
        name="test",
        model=models.ModelFactory.create(ModelSettings(MOONSHOT, "m", None, 60, 20, 1)),
        system_prompt="Do the work.",
        tools=[],
        request="Finish.",
        max_steps=5,
        max_seconds=60,
        on_progress=lambda progress: None,
    )

    assert report == "Done."
    assert sleeps == [5]


def test_mimo_caps_an_answer_unless_its_profile_says_otherwise(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MIMO_API_KEY", "mimo-key")
    write_profiles(
        '[long]\nprovider = "mimo"\nmodel = "mimo-v2.6-pro"\nmax_output_tokens = 4096\n'
    )
    configure('[roles]\ndefault = "mimo:mimo-v2.6-pro"\nplan = "long"\n')
    roles = settings.model_settings(["implement", "plan"])

    def payload(role: str) -> dict[str, object]:
        model = models.ModelFactory.create(roles[role])
        return model._get_request_payload([HumanMessage("Plan it.")])  # type: ignore[attr-defined]

    assert payload("implement")["max_output_tokens"] == 32_768
    assert payload("plan")["max_output_tokens"] == 4096


class _StreamServer(ThreadingHTTPServer):
    """A model server whose streamed answer never brings a word of it.

    It sends an SSE comment every 50 ms, as a server keeping the connection
    alive does, or with `pings` False, nothing after the headers. The Gemini
    client fails on a comment, so it gets blank lines instead.
    """

    daemon_threads = True
    pings = True
    ping = b": ping\n\n"


class _StreamHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.flush()
        for _ in range(200):
            time.sleep(0.05)
            if cast(_StreamServer, self.server).pings:
                try:
                    self.wfile.write(cast(_StreamServer, self.server).ping)
                    self.wfile.flush()
                except OSError:
                    return

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture
def stream_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[_StreamServer]:
    monkeypatch.setenv("STREAM_SERVER_KEY", "key")
    server = _StreamServer(("127.0.0.1", 0), _StreamHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _served_model(server: _StreamServer, api: str, timeout: int) -> BaseChatModel:
    host, port = server.server_address[:2]
    path = {"anthropic": "/anthropic", "gemini": ""}.get(api, "/v1")
    provider = Provider(
        "server",
        api,
        base_url=f"http://{host}:{port}{path}",
        api_key_env="STREAM_SERVER_KEY",
    )
    # No retries: each would wait for real, and other tests cover them.
    return models.ModelFactory.create(
        ModelSettings(provider, "m", None, timeout, 20, max_retries=0)
    )


@pytest.mark.parametrize("api", models.APIS)
def test_a_stream_kept_alive_without_an_answer_ends_at_the_time_limit(
    stream_server: _StreamServer, api: str
) -> None:
    if api == "gemini":
        stream_server.ping = b"\n\n"
    started = time.monotonic()

    with pytest.raises(TimeLimitError, match="time limit of 1 seconds"):
        agent.run_agent(
            name="test",
            model=_served_model(stream_server, api, timeout=5),
            system_prompt="Do the work.",
            tools=[],
            request="Finish.",
            max_steps=5,
            max_seconds=1,
            on_progress=lambda progress: None,
        )

    # Neither the request's timeout nor the server's 10 s answer ended it.
    assert time.monotonic() - started < 4


@pytest.mark.parametrize("api", models.APIS)
def test_a_stream_that_goes_silent_is_a_model_timeout(
    stream_server: _StreamServer, api: str
) -> None:
    stream_server.pings = False

    with pytest.raises(ModelTimeoutError):
        _served_model(stream_server, api, timeout=1).invoke("hi")


class _GeminiServer(ThreadingHTTPServer):
    """A Gemini server that streams each scripted answer in turn.

    An answer is a list of events, each a `GenerateContentResponse`. `bodies`
    keeps the requests it got.
    """

    daemon_threads = True

    def __init__(self, answers: list[list[dict[str, Any]]]) -> None:
        super().__init__(("127.0.0.1", 0), _GeminiHandler)
        self.answers = answers
        self.bodies: list[dict[str, Any]] = []


class _GeminiHandler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        server = cast(_GeminiServer, self.server)
        server.bodies.append(
            json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        )
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in server.answers.pop(0):
            self.wfile.write(b"data: " + json.dumps(event).encode() + b"\r\n\r\n")
            self.wfile.flush()

    def log_message(self, format: str, *args: Any) -> None:
        pass


def _gemini_event(parts: list[dict[str, Any]], tokens: tuple[int, int, int]) -> dict:
    """One streamed event; Gemini reports the answer's tokens so far in each."""
    prompt, answer, cached = tokens
    return {
        "candidates": [{"content": {"role": "model", "parts": parts}, "index": 0}],
        "usageMetadata": {
            "promptTokenCount": prompt,
            "candidatesTokenCount": answer,
            "totalTokenCount": prompt + answer,
            "cachedContentTokenCount": cached,
        },
    }


def test_gemini_counts_each_answer_once_and_gets_its_signature_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-key")
    call = {"functionCall": {"name": "read_file", "args": {"path": "app.py"}}}
    server = _GeminiServer(
        [
            [_gemini_event([{**call, "thoughtSignature": "c2lnbmVk"}], (100, 5, 40))],
            [
                _gemini_event([{"text": "Done"}], (200, 1, 150)),
                _gemini_event([{"text": ", all of it."}], (200, 6, 150)),
            ],
        ]
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address[:2]
    provider = Provider(
        "server",
        "gemini",
        base_url=f"http://{host}:{port}",
        api_key_env="GEMINI_API_KEY",
    )

    @tool
    def read_file(path: str) -> str:
        """Read a file."""
        return "VALUE = 1"

    seen: list[agent.AgentProgress] = []
    try:
        agent.run_agent(
            name="test",
            model=models.ModelFactory.create(
                ModelSettings(provider, "gemini-3.6-flash", "medium", 60, 20)
            ),
            system_prompt="Do the work.",
            tools=[read_file],
            request="Read app.py.",
            max_steps=5,
            max_seconds=60,
            on_progress=seen.append,
        )
    finally:
        server.shutdown()
        server.server_close()

    first, second = server.bodies
    assert first["generationConfig"]["thinkingConfig"] == {"thinking_level": "MEDIUM"}
    (sent_call,) = [
        part for part in second["contents"][1]["parts"] if "functionCall" in part
    ]
    assert sent_call["thoughtSignature"] == "c2lnbmVk"
    assert [
        {kind: request[kind] for kind in ("input", "output", "cache_read")}
        for request in seen[-1].requests
    ] == [
        {"input": 100, "output": 5, "cache_read": 40},
        {"input": 200, "output": 6, "cache_read": 150},
    ]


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

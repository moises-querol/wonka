from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any, cast

import pytest
from helpers import configure
from langchain_anthropic import ChatAnthropic
from langchain_core.exceptions import (
    ModelAPIError,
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
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from wonka import agent, models, settings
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


def test_without_a_config_file_names_resolve_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("WONKA_CONFIG")
    monkeypatch.setenv("HOME", "/nonexistent")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.setenv("MIMO_API_KEY", "mimo-key")
    monkeypatch.setenv("MOONSHOT_API_KEY", "moonshot-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-key")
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
        "ollama:qwen3:8b": {
            **openai,
            "model": "qwen3:8b",
            "api_key": "no-key",
            "base_url": "http://localhost:11434/v1",
            "use_responses_api": False,
        },
        "OLLAMA:qwen3": {
            **openai,
            "model": "qwen3",
            "api_key": "no-key",
            "base_url": "http://localhost:11434/v1",
            "use_responses_api": False,
        },
    }
    for name, configured in expected.items():
        monkeypatch.setenv("WONKA_MODEL", name)
        assert create() == configured, name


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


def test_ollama_honours_its_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    configure('[providers.ollama]\nbase_url = "http://gpu-box:11434/v1"\n')
    monkeypatch.setenv("WONKA_MODEL", "ollama:llama3.1")

    assert create()["base_url"] == "http://gpu-box:11434/v1"


def test_moonshot_honours_its_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    configure('[providers.moonshot]\nbase_url = "https://api.moonshot.cn/v1"\n')
    monkeypatch.setenv("MOONSHOT_API_KEY", "moonshot-key")
    monkeypatch.setenv("WONKA_MODEL", "kimi-k2.6")

    assert create()["base_url"] == "https://api.moonshot.cn/v1"


def test_wonka_model_may_name_a_profile_with_its_tuning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WONKA_MODEL", "slow")
    configure(
        '[profiles.slow]\nprovider = "ollama"\nmodel = "qwen3"\n'
        'reasoning_effort = "low"\ntimeout_seconds = 600\n'
        "[max_agent_steps]\ndefault = 60\n"
    )

    found = settings.model_settings(["implement"])["implement"]

    assert (found.reasoning_effort, found.timeout, found.max_agent_steps) == (
        "low",
        600,
        60,
    )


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


class RetryAfterError(ModelRateLimitError):
    response = SimpleNamespace(headers={"retry-after": "7"})


class MoonshotCreditError(ModelRateLimitError):
    type = "exceeded_current_quota_error"
    code = None


class OpenAIQuotaError(ModelRateLimitError):
    type = "insufficient_quota"
    code = "insufficient_quota"


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record the waits between retries instead of waiting."""
    waited: list[float] = []
    monkeypatch.setattr(models.time, "sleep", waited.append)
    monkeypatch.setenv("MOONSHOT_API_KEY", "moonshot-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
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


@pytest.mark.parametrize(
    ("provider", "client"), [(MOONSHOT, ChatOpenAI), (ANTHROPIC, ChatAnthropic)]
)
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
        (3, ModelTimeoutError("slow")),
        (5, MoonshotCreditError("Your credit balance is running low")),
        (5, OpenAIQuotaError("You exceeded your current quota")),
    ],
    ids=["no retries", "timeout", "spent credit", "spent quota"],
)
def test_no_retry_without_retries_after_a_timeout_or_on_a_spent_quota(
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


def test_the_wait_doubles_up_to_a_minute_unless_the_provider_names_one() -> None:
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
    configure(
        '[profiles.long]\nprovider = "mimo"\nmodel = "mimo-v2.6-pro"\n'
        "max_output_tokens = 4096\n"
        '[roles]\ndefault = "mimo:mimo-v2.6-pro"\nplan = "long"\n'
    )
    roles = settings.model_settings(["implement", "plan"])

    def payload(role: str) -> dict[str, object]:
        model = models.ModelFactory.create(roles[role])
        return model._get_request_payload([HumanMessage("Plan it.")])  # type: ignore[attr-defined]

    assert payload("implement")["max_output_tokens"] == 32_768
    assert payload("plan")["max_output_tokens"] == 4096


def test_a_profile_s_output_cap_must_be_positive() -> None:
    configure(
        '[profiles.long]\nprovider = "mimo"\nmodel = "m"\nmax_output_tokens = 0\n'
    )

    with pytest.raises(ValueError, match="needs `max_output_tokens` as a positive"):
        settings.config()


class _StreamServer(ThreadingHTTPServer):
    """A model server whose streamed answer never brings a word of it.

    It sends an SSE comment every 50 ms, as a server keeping the connection
    alive does, or with `pings` False, nothing after the headers.
    """

    daemon_threads = True
    pings = True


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
                    self.wfile.write(b": ping\n\n")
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
    path = "/anthropic" if api == "anthropic" else "/v1"
    provider = Provider(
        "server",
        api,
        base_url=f"http://{host}:{port}{path}",
        api_key_env="STREAM_SERVER_KEY",
    )
    return models.ModelFactory.create(ModelSettings(provider, "m", None, timeout, 20))


@pytest.mark.parametrize("api", ["anthropic", "openai-responses", "openai-chat"])
def test_a_stream_kept_alive_without_an_answer_ends_at_the_time_limit(
    stream_server: _StreamServer, api: str
) -> None:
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


@pytest.mark.parametrize("api", ["anthropic", "openai-responses", "openai-chat"])
def test_a_stream_that_goes_silent_is_a_model_timeout(
    stream_server: _StreamServer, api: str
) -> None:
    stream_server.pings = False

    with pytest.raises(ModelTimeoutError):
        _served_model(stream_server, api, timeout=1).invoke("hi")

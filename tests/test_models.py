from __future__ import annotations

from typing import Any

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from wonka import models, settings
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
    openai = {
        "client": "openai",
        "api_key": "test-key",
        "base_url": None,
        "reasoning_effort": "medium",
        "timeout": 120,
        "max_retries": 0,
        "use_responses_api": True,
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
            "use_responses_api": False,
        },
        "moonshot-v1-128k": {
            **openai,
            "model": "moonshot-v1-128k",
            "api_key": "moonshot-key",
            "base_url": "https://api.moonshot.ai/v1",
            "use_responses_api": False,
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


def test_ollama_honours_its_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://gpu-box:11434/v1")
    monkeypatch.setenv("WONKA_MODEL", "ollama:llama3.1")

    assert create()["base_url"] == "http://gpu-box:11434/v1"


def test_moonshot_honours_its_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MOONSHOT_BASE_URL", "https://api.moonshot.cn/v1")
    monkeypatch.setenv("MOONSHOT_API_KEY", "moonshot-key")
    monkeypatch.setenv("WONKA_MODEL", "kimi-k2.6")

    assert create()["base_url"] == "https://api.moonshot.cn/v1"


def test_settings_from_the_environment_apply_to_every_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WONKA_MODEL", "ollama:qwen3")
    monkeypatch.setenv("WONKA_REASONING_EFFORT", "low")
    monkeypatch.setenv("WONKA_MODEL_TIMEOUT_SECONDS", "600")
    monkeypatch.setenv("WONKA_MAX_AGENT_STEPS", "60")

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
    }
    assert isinstance(model, ChatOpenAI)
    assert "reasoning_effort" not in model._default_params


def test_anthropic_rejects_an_effort_it_does_not_know(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    provider = models.builtin_providers()["anthropic"]

    with pytest.raises(ValueError, match="does not accept reasoning effort 'turbo'"):
        models.ModelFactory.create(ModelSettings(provider, "claude-x", "turbo", 60, 20))

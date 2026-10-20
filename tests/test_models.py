from __future__ import annotations

import pytest

from wonka import models, settings
from wonka.models import ModelSettings, Provider


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    """Record the arguments each chat model class is built with."""
    calls: dict[str, object] = {}

    def fake(name: str) -> object:
        def build(**kwargs: object) -> object:
            calls.clear()
            calls.update(kwargs, client=name)
            return object()

        return build

    monkeypatch.setattr(models, "ChatOpenAI", fake("openai"))
    monkeypatch.setattr(models, "ChatAnthropic", fake("anthropic"))
    return calls


def create() -> None:
    models.ModelFactory.create(settings.model_settings(["plan"])["plan"])


def test_without_a_config_file_names_resolve_as_before(
    monkeypatch: pytest.MonkeyPatch, captured: dict[str, object]
) -> None:
    monkeypatch.delenv("WONKA_CONFIG")
    monkeypatch.setenv("HOME", "/nonexistent")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "anthropic-key")
    monkeypatch.setenv("MIMO_API_KEY", "mimo-key")
    expected = {
        "gpt-5.6-Terra": {
            "client": "openai",
            "model": "gpt-5.6-Terra",
            "api_key": "test-key",
            "reasoning_effort": "medium",
            "timeout": 120,
            "max_retries": 0,
            "use_responses_api": True,
        },
        "ft:gpt-4o:acme::abc": {
            "client": "openai",
            "model": "ft:gpt-4o:acme::abc",
            "api_key": "test-key",
            "reasoning_effort": "medium",
            "timeout": 120,
            "max_retries": 0,
            "use_responses_api": True,
        },
        "claude-sonnet-4-5": {
            "client": "anthropic",
            "model": "claude-sonnet-4-5",
            "api_key": "anthropic-key",
            "reasoning_effort": "medium",
            "timeout": 120,
            "max_retries": 0,
        },
        "mimo-v2.6-pro": {
            "client": "openai",
            "model": "mimo-v2.6-pro",
            "api_key": "mimo-key",
            "base_url": "https://api.xiaomimimo.com/v1",
            "reasoning_effort": "medium",
            "timeout": 120,
            "max_retries": 0,
            "use_responses_api": True,
        },
        "ollama:qwen3:8b": {
            "client": "openai",
            "model": "qwen3:8b",
            "api_key": "no-key",
            "base_url": "http://localhost:11434/v1",
            "reasoning_effort": "medium",
            "timeout": 120,
            "max_retries": 0,
            "use_responses_api": False,
        },
    }
    for name, arguments in expected.items():
        monkeypatch.setenv("WONKA_MODEL", name)
        create()
        assert captured == arguments, name


def test_ollama_honours_its_base_url(
    monkeypatch: pytest.MonkeyPatch, captured: dict[str, object]
) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://gpu-box:11434/v1")
    monkeypatch.setenv("WONKA_MODEL", "ollama:llama3.1")

    create()

    assert captured["base_url"] == "http://gpu-box:11434/v1"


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
    captured: dict[str, object],
) -> None:
    provider = Provider("box", "openai-chat", "http://box/v1", "BOX_API_KEY")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("BOX_API_KEY", "box-key")
        models.ModelFactory.create(ModelSettings(provider, "qwen", None, 600, 20))

    assert captured == {
        "client": "openai",
        "model": "qwen",
        "api_key": "box-key",
        "base_url": "http://box/v1",
        "timeout": 600,
        "max_retries": 0,
        "use_responses_api": False,
    }

from __future__ import annotations

import pytest

from wonka import models


def test_factory_creates_openai_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_openai(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(models, "ChatOpenAI", fake_chat_openai)

    models.ModelFactory.create("test-model", "medium", 120)

    assert captured["use_responses_api"] is True


def test_factory_creates_mimo_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_openai(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setenv("MIMO_API_KEY", "mimo-test-key")
    monkeypatch.setattr(models, "ChatOpenAI", fake_chat_openai)

    models.ModelFactory.create("mimo-v2.6-pro", "medium", 120)

    assert captured == {
        "model": "mimo-v2.6-pro",
        "api_key": "mimo-test-key",
        "base_url": "https://api.xiaomimimo.com/v1",
        "reasoning_effort": "medium",
        "timeout": 120,
        "max_retries": 0,
        "use_responses_api": True,
    }


def test_factory_creates_anthropic_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_anthropic(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(models, "ChatAnthropic", fake_chat_anthropic)

    models.ModelFactory.create("claude-sonnet-4-5", "medium", 120)

    assert captured == {
        "model": "claude-sonnet-4-5",
        "reasoning_effort": "medium",
        "timeout": 120,
        "max_retries": 0,
    }


def test_factory_creates_ollama_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_openai(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.delenv("OLLAMA_BASE_URL", raising=False)
    monkeypatch.setattr(models, "ChatOpenAI", fake_chat_openai)

    models.ModelFactory.create("ollama:qwen3:8b", "medium", 120)

    assert captured == {
        "model": "qwen3:8b",
        "api_key": "ollama",
        "base_url": "http://localhost:11434/v1",
        "reasoning_effort": "medium",
        "timeout": 120,
        "max_retries": 0,
        "use_responses_api": False,
    }


def test_factory_honours_ollama_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_chat_openai(**kwargs: object) -> object:
        captured.update(kwargs)
        return object()

    monkeypatch.setenv("OLLAMA_BASE_URL", "http://gpu-box:11434/v1")
    monkeypatch.setattr(models, "ChatOpenAI", fake_chat_openai)

    models.ModelFactory.create("ollama:llama3.1", "medium", 120)

    assert captured["base_url"] == "http://gpu-box:11434/v1"


def test_factory_owns_provider_credential_requirements() -> None:
    assert models.ModelFactory.required_api_key("claude-sonnet-4-5") == (
        "ANTHROPIC_API_KEY"
    )
    assert models.ModelFactory.required_api_key("gpt-5.6-Terra") == "OPENAI_API_KEY"
    assert models.ModelFactory.required_api_key("mimo-v2.6-pro") == "MIMO_API_KEY"
    assert models.ModelFactory.required_api_key("ollama:qwen3") is None

from __future__ import annotations

from contextlib import contextmanager

import pytest
from conftest import FakeAgentRuns

from wonka import agent


def _run(record_usage: object = lambda usage: None) -> str:
    return agent.run_agent(
        model=object(),
        system_prompt="Do the work.",
        tools=[],
        request="Add a test.",
        max_iterations=5,
        record_usage=record_usage,
    )


def test_agent_limits_model_calls_not_tool_calls(agent_runs: FakeAgentRuns) -> None:
    _run()

    middleware = agent_runs.created[0]["middleware"]
    assert len(middleware) == 1
    assert middleware[0].run_limit == 5
    assert agent_runs.configs == [{"recursion_limit": 20}]
    assert agent_runs.requests == ["Add a test."]


def test_agent_returns_its_final_message(agent_runs: FakeAgentRuns) -> None:
    agent_runs.reply = "Changed app.py."

    assert _run() == "Changed app.py."


def test_agent_records_usage_even_when_it_fails(
    agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = {"test-model": {"input_tokens": 10, "output_tokens": 20}}

    @contextmanager
    def fake_usage_callback() -> object:
        yield type("Usage", (), {"usage_metadata": usage})()

    monkeypatch.setattr(agent, "get_usage_metadata_callback", fake_usage_callback)
    agent_runs.error = RuntimeError("provider failed")
    recorded: list[dict[str, object]] = []

    with pytest.raises(RuntimeError, match="provider failed"):
        _run(recorded.append)

    assert recorded == [usage]

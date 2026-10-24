from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import cast

import pytest
from helpers import FakeAgentRuns, Terminal
from langchain_core.language_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from wonka import agent
from wonka.agent import AgentProgress, StepLimitError
from wonka.tools import repository_tools


class ScriptedModel(FakeMessagesListChatModel):
    """A real LangChain chat model that replays prepared messages."""

    def bind_tools(self, tools: object, **kwargs: object) -> ScriptedModel:
        return self


def _run(
    on_progress: Callable[[AgentProgress], None] = lambda progress: None,
) -> str:
    return agent.run_agent(
        name="test",
        model=cast(BaseChatModel, object()),
        system_prompt="Do the work.",
        tools=[],
        request="Add a test.",
        max_steps=5,
        on_progress=on_progress,
    )


def test_agent_step_limit_is_the_configured_number(agent_runs: FakeAgentRuns) -> None:
    _run()

    assert "middleware" not in agent_runs.created[0]
    assert agent_runs.configs == [{"recursion_limit": 5}]
    assert agent_runs.requests == ["Add a test."]


def test_agent_reports_usage_even_when_it_fails(
    agent_runs: FakeAgentRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage: dict[str, object] = {"test-model": {"input_tokens": 10, "output_tokens": 20}}

    @contextmanager
    def fake_usage_callback() -> Iterator[object]:
        yield type("Usage", (), {"usage_metadata": usage})()

    monkeypatch.setattr(agent, "get_usage_metadata_callback", fake_usage_callback)
    agent_runs.error = RuntimeError("provider failed")
    seen: list[AgentProgress] = []

    with pytest.raises(RuntimeError, match="provider failed"):
        _run(seen.append)

    assert seen == [AgentProgress([], usage)]


def test_real_agent_calls_tools_and_reports_them_without_file_content(
    tmp_path: Path,
) -> None:
    model = ScriptedModel(
        responses=[
            AIMessage(
                "",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"path": "app.py", "content": "answer = 42\n"},
                        "id": "call-1",
                    }
                ],
            ),
            AIMessage("Wrote app.py."),
        ]
    )
    seen: list[AgentProgress] = []

    report = agent.run_agent(
        name="test",
        model=model,
        system_prompt="Do the work.",
        tools=repository_tools(tmp_path, 10),
        request="Create app.py.",
        max_steps=5,
        on_progress=seen.append,
    )

    assert report == "Wrote app.py."
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "answer = 42\n"
    assert seen[-1].tool_calls == [{"tool": "write_file", "path": "app.py"}]


def test_real_agent_stops_at_the_step_limit(tmp_path: Path) -> None:
    call = AIMessage(
        "", tool_calls=[{"name": "list_files", "args": {"path": "."}, "id": "call-1"}]
    )
    seen: list[AgentProgress] = []

    with pytest.raises(StepLimitError):
        agent.run_agent(
            name="test",
            model=ScriptedModel(responses=[call]),
            system_prompt="Do the work.",
            tools=repository_tools(tmp_path, 10),
            request="Loop.",
            max_steps=2,
            on_progress=seen.append,
        )

    assert seen[-1].tool_calls[0] == {"tool": "list_files", "path": "."}


@pytest.mark.parametrize(("limit", "finishes"), [(3, False), (4, True)])
def test_one_tool_round_and_an_answer_need_a_limit_of_four(
    tmp_path: Path, limit: int, finishes: bool
) -> None:
    model = ScriptedModel(
        responses=[
            AIMessage(
                "",
                tool_calls=[{"name": "list_files", "args": {"path": "."}, "id": "1"}],
            ),
            AIMessage("Done."),
        ]
    )

    def run() -> str:
        return agent.run_agent(
            name="test",
            model=model,
            system_prompt="Do the work.",
            tools=repository_tools(tmp_path, 10),
            request="List.",
            max_steps=limit,
            on_progress=lambda progress: None,
        )

    if finishes:
        assert run() == "Done."
    else:
        with pytest.raises(StepLimitError, match=f"limit of {limit} steps"):
            run()


def test_real_agent_keeps_going_after_a_refused_tool_call(tmp_path: Path) -> None:
    model = ScriptedModel(
        responses=[
            AIMessage(
                "",
                tool_calls=[
                    {"name": "read_file", "args": {"path": "missing.py"}, "id": "1"}
                ],
            ),
            AIMessage("The file does not exist."),
        ]
    )

    report = agent.run_agent(
        name="test",
        model=model,
        system_prompt="Do the work.",
        tools=repository_tools(tmp_path, 10),
        request="Read missing.py.",
        max_steps=10,
        on_progress=lambda progress: None,
    )

    assert report == "The file does not exist."


def test_agent_logs_each_tool_call_once_without_file_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    model = ScriptedModel(
        responses=[
            AIMessage(
                "",
                tool_calls=[
                    {
                        "name": "write_file",
                        "args": {"path": "app.py", "content": "SECRET = 1\n"},
                        "id": "1",
                    }
                ],
            ),
            AIMessage("Done."),
        ]
    )
    caplog.set_level(logging.DEBUG, logger="wonka")

    agent.run_agent(
        name="implementation",
        model=model,
        system_prompt="Do the work.",
        tools=repository_tools(tmp_path, 10),
        request="Write app.py.",
        max_steps=10,
        on_progress=lambda progress: None,
    )

    assert caplog.messages == [
        "implementation agent: started, limit of 10 steps",
        "implementation agent: write_file(path='app.py')",
        "implementation agent: finished after 1 tool calls; token usage {}",
    ]


def test_complete_returns_the_text_of_one_model_call() -> None:
    model = ScriptedModel(responses=[AIMessage("feat: add it\n\nBody.")])

    text, usage = agent.complete(model=model, system_prompt="Write.", request="Go.")

    assert text == "feat: add it\n\nBody."
    assert usage == {}


def test_agent_spins_on_a_terminal_while_it_waits_for_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    terminal = Terminal()
    monkeypatch.setattr(sys, "stdout", terminal)
    model = ScriptedModel(
        responses=[
            AIMessage(
                "",
                tool_calls=[{"name": "list_files", "args": {"path": "."}, "id": "1"}],
            ),
            AIMessage("Done."),
        ]
    )

    agent.run_agent(
        name="planning",
        model=model,
        system_prompt="Do the work.",
        tools=repository_tools(tmp_path, 10),
        request="List.",
        max_steps=10,
        on_progress=lambda progress: None,
    )

    output = terminal.getvalue()
    assert output.count("\r\x1b[K") == 2
    assert "⠋ planning agent: thinking 0s" in output
    assert output.endswith("\r\x1b[K")


def test_agent_leaves_out_the_calls_of_unlogged_tools(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    model = ScriptedModel(
        responses=[
            AIMessage(
                "",
                tool_calls=[
                    {"name": "list_files", "args": {"path": "."}, "id": "1"},
                    {"name": "read_file", "args": {"path": "app.py"}, "id": "2"},
                ],
            ),
            AIMessage("Done."),
        ]
    )
    caplog.set_level(logging.DEBUG, logger="wonka")

    agent.run_agent(
        name="test",
        model=model,
        system_prompt="Do the work.",
        tools=repository_tools(tmp_path, 10),
        request="Look.",
        max_steps=10,
        on_progress=lambda progress: None,
        unlogged_tools={"read_file"},
    )

    calls = [message for message in caplog.messages if "(path=" in message]
    assert calls == ["test agent: list_files(path='.')"]


def test_agent_counts_the_calls_of_unlogged_tools_in_one_entry(
    tmp_path: Path,
) -> None:
    (tmp_path / "app.py").write_text("print('hi')\n")
    model = ScriptedModel(
        responses=[
            AIMessage(
                "",
                tool_calls=[
                    {"name": "read_file", "args": {"path": "app.py"}, "id": "1"},
                    {"name": "list_files", "args": {"path": "."}, "id": "2"},
                    {"name": "read_file", "args": {"path": "app.py"}, "id": "3"},
                ],
            ),
            AIMessage("Done."),
        ]
    )
    progress: list[AgentProgress] = []

    agent.run_agent(
        name="test",
        model=model,
        system_prompt="Do the work.",
        tools=repository_tools(tmp_path, 10),
        request="Look.",
        max_steps=10,
        on_progress=progress.append,
        unlogged_tools={"read_file"},
    )

    assert progress[-1].tool_calls == [
        {"tool": "read_file", "calls": 2},
        {"tool": "list_files", "path": "."},
    ]

from __future__ import annotations

import itertools
import logging
import subprocess
import sys
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest
from helpers import PYTHON_DEFAULTS, FakeAgentRuns, Terminal, git
from langchain_core.language_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGenerationChunk

from wonka import agent, environment, models, tools
from wonka.agent import (
    AgentProgress,
    CutOffError,
    StepLimitError,
    TimeLimitError,
    cut_off,
)
from wonka.environment import recording
from wonka.sandbox import SandboxError
from wonka.tools import repository_tools
from wonka.workspace.log import CodeStep


class ScriptedModel(FakeMessagesListChatModel):
    """A real LangChain chat model that replays prepared messages."""

    def bind_tools(self, tools: object, **kwargs: object) -> ScriptedModel:
        return self


class EndlessAnswer(ScriptedModel):
    """A real chat model whose answer streams on and never ends."""

    streaming: bool = False

    def _stream(self, *args: Any, **kwargs: Any) -> Iterator[ChatGenerationChunk]:
        while True:
            yield ChatGenerationChunk(message=AIMessageChunk(content="thinking "))


def _tool_calls(*calls: tuple[str, dict[str, object]]) -> AIMessage:
    return AIMessage(
        "",
        tool_calls=[
            {"name": name, "args": args, "id": str(number)}
            for number, (name, args) in enumerate(calls, start=1)
        ],
    )


def _run_scripted(
    repository: Path,
    *responses: AIMessage,
    name: str = "test",
    max_steps: int = 10,
    on_progress: Callable[[AgentProgress], None] = lambda progress: None,
    unlogged_tools: Collection[str] = (),
) -> str:
    """Run a real agent whose model replays `responses` on a repository."""
    git(repository, "init", "--quiet")
    return agent.run_agent(
        name=name,
        model=ScriptedModel(responses=list(responses)),
        system_prompt="Do the work.",
        tools=repository_tools(repository, (PYTHON_DEFAULTS,), 10),
        request="Do it.",
        max_steps=max_steps,
        max_seconds=60,
        on_progress=on_progress,
        unlogged_tools=unlogged_tools,
    )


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
        max_seconds=60,
        on_progress=on_progress,
    )


def test_agent_step_limit_is_the_configured_number(agent_runs: FakeAgentRuns) -> None:
    _run()

    assert agent_runs.created[0]["system_prompt"] == (
        "Do the work.\n\nYour limit is 5 steps: at most 1 turns that call tools, "
        "then your final message. Plan the work to fit, and keep your last turns "
        "for the final checks you were asked to run, if any."
    )
    (config,) = agent_runs.configs
    assert config["recursion_limit"] == 5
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


def test_real_agent_calls_tools_and_reports_and_logs_them_without_file_content(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="wonka")
    seen: list[AgentProgress] = []

    report = _run_scripted(
        tmp_path,
        _tool_calls(("write_file", {"path": "app.py", "content": "SECRET = 1\n"})),
        AIMessage("Wrote app.py."),
        name="implementation",
        on_progress=seen.append,
    )

    assert report == "Wrote app.py."
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "SECRET = 1\n"
    assert seen[-1].tool_calls == [{"tool": "write_file", "path": "app.py", "turn": 1}]
    assert caplog.messages == [
        "Started the implementation agent with a limit of 10 steps",
        "implementation agent: write_file(path='app.py')",
        "Finished the implementation agent after 1 tool calls; token usage {}",
    ]


class RecordingModel(ScriptedModel):
    """A scripted model that keeps the tool results it was sent."""

    results: list[str]

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        self.results[:] = [
            str(message.content)
            for message in messages
            if isinstance(message, ToolMessage)
        ]
        return super()._generate(messages, *args, **kwargs)


def _run_batch(repository: Path, *calls: tuple[str, dict[str, object]]) -> list[str]:
    """Run an agent that asks for `calls` in one turn; return their results."""
    model = RecordingModel(
        responses=[_tool_calls(*calls), AIMessage("Done.")], results=[]
    )
    agent.run_agent(
        name="test",
        model=model,
        system_prompt="Do the work.",
        tools=repository_tools(repository, (PYTHON_DEFAULTS,), 10),
        request="Do it.",
        max_steps=10,
        max_seconds=60,
        on_progress=lambda progress: None,
    )
    return model.results


def _edit(old_text: str, new_text: str) -> tuple[str, dict[str, object]]:
    return "edit_file", {"path": "f.txt", "old_text": old_text, "new_text": new_text}


# A batch that ran its calls at once fails these only some of the time.
BATCH_REPEATS = 20
BATCH_LINE = "x" * 2000


def test_every_edit_of_a_batch_lands_whole(tmp_path: Path) -> None:
    target = tmp_path / "f.txt"
    for _ in range(BATCH_REPEATS):
        target.write_text(
            "".join(f"line {number} {BATCH_LINE}\n" for number in range(8))
        )

        results = _run_batch(
            tmp_path,
            *(_edit(f"line {number} ", f"L{number} ") for number in range(8)),
        )

        assert results == ["Edited f.txt"] * 8
        assert target.read_text() == "".join(
            f"L{number} {BATCH_LINE}\n" for number in range(8)
        )


def test_an_edit_sees_the_edit_before_it_in_its_batch(tmp_path: Path) -> None:
    target = tmp_path / "f.txt"
    for _ in range(BATCH_REPEATS):
        target.write_text(f"alpha {BATCH_LINE}\n")

        _run_batch(
            tmp_path,
            _edit("alpha", "beta"),
            _edit("beta", "gamma"),
            _edit("gamma", "delta"),
        )

        assert target.read_text() == f"delta {BATCH_LINE}\n"


def test_a_read_sees_the_edit_before_it_in_its_batch(tmp_path: Path) -> None:
    target = tmp_path / "f.txt"
    for _ in range(BATCH_REPEATS):
        target.write_text(f"old {BATCH_LINE}\n")

        results = _run_batch(
            tmp_path, _edit("old", "new"), ("read_file", {"path": "f.txt"})
        )

        assert results[1] == f"new {BATCH_LINE}\n"


def test_tool_calls_say_their_turn_and_which_failed(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    seen: list[AgentProgress] = []

    _run_scripted(
        tmp_path,
        _tool_calls(
            ("read_file", {"path": "app.py"}),
            ("read_file", {"path": "missing.py"}),
        ),
        _tool_calls(("read_file", {"path": "app.py"})),
        AIMessage("Done."),
        on_progress=seen.append,
    )

    assert seen[-1].tool_calls == [
        {"tool": "read_file", "path": "app.py", "turn": 1},
        {"tool": "read_file", "path": "missing.py", "turn": 1, "error": True},
        {"tool": "read_file", "path": "app.py", "turn": 2},
    ]


def test_a_file_that_starts_with_error_is_no_failed_call(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("Error: not ours\n", encoding="utf-8")
    seen: list[AgentProgress] = []

    _run_scripted(
        tmp_path,
        _tool_calls(("read_file", {"path": "notes.txt"})),
        AIMessage("Done."),
        on_progress=seen.append,
    )

    assert seen[-1].tool_calls == [
        {"tool": "read_file", "path": "notes.txt", "turn": 1}
    ]


def test_the_step_limit_keeps_the_conversation_for_a_transcript(
    tmp_path: Path,
) -> None:
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")

    with pytest.raises(StepLimitError) as raised:
        _run_scripted(
            tmp_path,
            _tool_calls(("read_file", {"path": "app.py"})),
            max_steps=2,
        )

    assert raised.value.messages[0].text == "Do it."
    text = agent.transcript(raised.value.messages, 1000)
    assert text.splitlines()[0] == "Tool call: read_file(path='app.py')"
    assert "x = 1" in text
    assert agent.transcript(raised.value.messages, 40) == text.split("\n", 1)[1]


def test_an_agent_still_answering_at_its_time_limit_is_stopped_mid_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seconds = itertools.count()
    monkeypatch.setattr(models.time, "monotonic", lambda: next(seconds))

    with pytest.raises(TimeLimitError, match="time limit of 30 seconds") as raised:
        agent.run_agent(
            name="test",
            model=EndlessAnswer(responses=[], streaming=True),
            system_prompt="Do the work.",
            tools=repository_tools(tmp_path, (PYTHON_DEFAULTS,), 10),
            request="Do it.",
            max_steps=10,
            max_seconds=30,
            on_progress=lambda progress: None,
        )

    # Handled as a step limit: the round keeps its work and is cut short.
    assert isinstance(raised.value, StepLimitError)
    assert raised.value.messages[0].text == "Do it."


def test_usage_adds_up_per_model() -> None:
    first = {"a": {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3}}
    second = {
        "a": {"input_tokens": 10, "output_tokens": 20, "total_tokens": 30},
        "b": {"input_tokens": 5, "output_tokens": 5, "total_tokens": 10},
    }

    assert agent.combined_usage(first, second) == {
        "a": {"input_tokens": 11, "output_tokens": 22, "total_tokens": 33},
        "b": {"input_tokens": 5, "output_tokens": 5, "total_tokens": 10},
    }


@pytest.mark.parametrize(("limit", "finishes"), [(3, False), (4, True)])
def test_one_tool_round_and_an_answer_need_a_limit_of_four(
    tmp_path: Path, limit: int, finishes: bool
) -> None:
    def run() -> str:
        return _run_scripted(
            tmp_path,
            _tool_calls(("list_files", {"path": "."})),
            AIMessage("Done."),
            max_steps=limit,
        )

    if finishes:
        assert run() == "Done."
    else:
        with pytest.raises(StepLimitError, match=f"limit of {limit} steps"):
            run()


def test_commands_of_a_real_agent_reach_the_recorder_set_around_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded: list[CodeStep] = []
    monkeypatch.setattr(
        environment.subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(arguments, 0, "", ""),
    )

    @contextmanager
    def record(entry: CodeStep) -> Iterator[None]:
        recorded.append(entry)
        yield

    with recording(record):
        _run_scripted(
            tmp_path,
            _tool_calls(
                ("run_command", {"command": "pytest --version"}),
                ("run_command", {"command": "ruff check"}),
            ),
            AIMessage("Done."),
        )

    assert [step["command"][0] for step in recorded] == ["pytest", "ruff"]
    assert [step["exit_code"] for step in recorded] == [0, 0]


def test_a_sandbox_failure_stops_a_real_agent_instead_of_reaching_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*args: object) -> None:
        raise SandboxError("podman could not run the image")

    monkeypatch.setattr(tools, "run_module", fails)
    with pytest.raises(SandboxError, match="could not run the image"):
        _run_scripted(
            tmp_path,
            _tool_calls(("run_command", {"command": "pytest"})),
            AIMessage("It is the image; I will change the code."),
        )


def test_complete_returns_the_text_of_one_model_call() -> None:
    model = ScriptedModel(responses=[AIMessage("feat: add it\n\nBody.")])

    text, usage = agent.complete(model=model, system_prompt="Write.", request="Go.")

    assert text == "feat: add it\n\nBody."
    assert usage == {}


def test_agent_spins_on_a_terminal_with_its_step_while_it_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    terminal = Terminal()
    monkeypatch.setattr(sys, "stdout", terminal)

    _run_scripted(
        tmp_path,
        _tool_calls(("list_files", {"path": "."})),
        AIMessage("Done."),
        name="planning",
    )

    output = terminal.getvalue()
    assert output.count("\r\x1b[K") == 2
    assert "⠋ planning agent: step 1 of 10, thinking 0s" in output
    assert "⠋ planning agent: step 3 of 10, thinking 0s" in output
    assert output.endswith("\r\x1b[K")


def test_unlogged_tools_are_counted_in_one_entry_and_left_out_of_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "app.py").write_text("print('hi')\n")
    caplog.set_level(logging.DEBUG, logger="wonka")
    progress: list[AgentProgress] = []

    _run_scripted(
        tmp_path,
        _tool_calls(
            ("read_file", {"path": "app.py"}),
            ("list_files", {"path": "."}),
            ("read_file", {"path": "app.py"}),
        ),
        AIMessage("Done."),
        on_progress=progress.append,
        unlogged_tools={"read_file"},
    )

    assert progress[-1].tool_calls == [
        {"tool": "read_file", "calls": 2},
        {"tool": "list_files", "path": ".", "turn": 1},
    ]
    calls = [message for message in caplog.messages if "(path=" in message]
    assert calls == ["test agent: list_files(path='.')"]


@pytest.mark.parametrize(
    "metadata",
    [
        {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}},
        {"finish_reason": "length"},
        {"stop_reason": "max_tokens"},
    ],
)
def test_an_answer_cut_off_at_the_output_limit_is_refused_before_its_tools_run(
    tmp_path: Path, metadata: dict[str, object]
) -> None:
    seen: list[AgentProgress] = []
    looping = _tool_calls(("write_file", {"path": "app.py", "content": "x"}))
    looping.response_metadata = metadata

    with pytest.raises(CutOffError, match="planning agent's answer was cut off"):
        _run_scripted(
            tmp_path,
            looping,
            AIMessage("Done."),
            name="planning",
            on_progress=seen.append,
        )

    assert not (tmp_path / "app.py").exists()
    assert seen[-1].tool_calls == [{"tool": "write_file", "path": "app.py", "turn": 1}]


def test_a_whole_answer_is_not_cut_off() -> None:
    assert not cut_off(AIMessage("Done.", response_metadata={"status": "completed"}))
    assert not cut_off(AIMessage("Done.", response_metadata={"finish_reason": "stop"}))


def test_the_last_progress_says_the_step_limit_stopped_the_agent(
    tmp_path: Path,
) -> None:
    seen: list[AgentProgress] = []

    with pytest.raises(StepLimitError):
        _run_scripted(
            tmp_path,
            *[_tool_calls(("list_files", {"path": "."})) for _ in range(5)],
            max_steps=3,
            on_progress=seen.append,
        )

    assert seen[-1].limit == "steps"
    assert all(update.limit is None for update in seen[:-1])


def _answer(content: str = "Done.", **usage: Any) -> AIMessage:
    return AIMessage(content, usage_metadata=cast(Any, usage) or None)


def test_an_agent_records_each_model_request_without_the_kinds_it_had_none_of(
    tmp_path: Path,
) -> None:
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    seen: list[AgentProgress] = []
    asks = _tool_calls(("read_file", {"path": "app.py"}))
    asks.usage_metadata = cast(
        Any,
        {
            "input_tokens": 120,
            "output_tokens": 8,
            "total_tokens": 128,
            "input_token_details": {"cache_read": 0, "cache_creation": 110},
        },
    )
    answer = _answer(
        input_tokens=190,
        output_tokens=12,
        total_tokens=202,
        input_token_details={"cache_read": 110, "cache_creation": 75},
    )

    _run_scripted(tmp_path, asks, answer, on_progress=seen.append)

    requests = seen[-1].requests
    assert [
        {k: v for k, v in r.items() if k not in ("seconds", "at")} for r in requests
    ] == [
        {"input": 120, "output": 8, "cache_write": 110},
        {"input": 190, "output": 12, "cache_read": 110, "cache_write": 75},
    ]
    assert all(isinstance(r["seconds"], float) for r in requests)
    assert all(datetime.fromisoformat(str(r["at"])).tzinfo for r in requests)
    assert seen[-1].retries == 0


class BrokenAnswer(ScriptedModel):
    """A real chat model whose answer dies with `error` after its first piece."""

    streaming: bool = False
    error: Any = None

    def _stream(self, *args: Any, **kwargs: Any) -> Iterator[ChatGenerationChunk]:
        yield ChatGenerationChunk(message=AIMessageChunk(content="thinking "))
        raise self.error


@pytest.mark.parametrize(
    ("error", "name"),
    [
        (RuntimeError("connection lost"), "RuntimeError"),
        (KeyboardInterrupt(), "KeyboardInterrupt"),
    ],
)
def test_an_answer_that_dies_midway_is_recorded_as_failed_with_no_tokens(
    tmp_path: Path, error: BaseException, name: str
) -> None:
    seen: list[AgentProgress] = []

    with pytest.raises(type(error)):
        agent.run_agent(
            name="test",
            model=BrokenAnswer(responses=[], streaming=True, error=error),
            system_prompt="Do the work.",
            tools=repository_tools(tmp_path, (PYTHON_DEFAULTS,), 10),
            request="Do it.",
            max_steps=10,
            max_seconds=60,
            on_progress=seen.append,
        )

    (request,) = seen[-1].requests
    assert request["failed"] == name
    assert set(request) == {"failed", "seconds", "at"}
    assert seen[-1].usage == {}


def test_an_agent_stopped_at_its_time_limit_keeps_the_requests_so_far(
    tmp_path: Path,
) -> None:
    seen: list[AgentProgress] = []

    with pytest.raises(TimeLimitError):
        agent.run_agent(
            name="test",
            model=BrokenAnswer(
                responses=[], streaming=True, error=models.OutOfTimeError()
            ),
            system_prompt="Do the work.",
            tools=repository_tools(tmp_path, (PYTHON_DEFAULTS,), 10),
            request="Do it.",
            max_steps=10,
            max_seconds=60,
            on_progress=seen.append,
        )

    assert seen[-1].limit == "time"
    assert seen[-1].requests[0]["failed"] == "OutOfTimeError"

from __future__ import annotations

import functools
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import tool

from wonka import agent
from wonka.agent import AgentProgress, StepLimitError
from wonka.tool_results import PLACEHOLDER, ClearOldToolResults

# Each result is about 500 tokens by the approximate count.
RESULT_CHARS = 2_000


@tool
def fetch(page: int) -> str:
    """Return a long page."""
    return f"page {page} " + "x" * RESULT_CHARS


@tool
def note(text: str) -> str:
    """Return a short acknowledgement."""
    return "Noted."


class RequestRecordingModel(FakeMessagesListChatModel):
    """A scripted model that keeps the messages of every request it was sent."""

    requests: list[list[BaseMessage]]

    def bind_tools(self, tools: object, **kwargs: object) -> RequestRecordingModel:
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        self.requests.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


def _call(name: str, number: int, **args: object) -> AIMessage:
    return AIMessage(
        "", tool_calls=[{"name": name, "args": args, "id": f"{name}-{number}"}]
    )


def _results(request: list[BaseMessage]) -> list[str]:
    """Each tool result of a request: "cleared", or the page it holds."""
    return [
        "cleared"
        if message.content == PLACEHOLDER
        else str(message.content).split(" x")[0]
        for message in request
        if isinstance(message, ToolMessage)
    ]


@pytest.fixture
def low_trigger(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear past about six results, down to about two, keeping the last two."""
    monkeypatch.setattr(
        agent,
        "ClearOldToolResults",
        functools.partial(ClearOldToolResults, trigger=3_000, target=1_000, kept=2),
    )


def _run(
    *responses: AIMessage,
    max_steps: int = 40,
    on_progress: Any = lambda progress: None,
) -> RequestRecordingModel:
    model = RequestRecordingModel(responses=list(responses), requests=[])
    agent.run_agent(
        name="test",
        model=model,
        system_prompt="Do the work.",
        tools=[fetch, note],
        request="Do it.",
        max_steps=max_steps,
        max_seconds=60,
        on_progress=on_progress,
    )
    return model


@pytest.mark.usefixtures("low_trigger")
def test_old_results_are_cleared_in_batches_that_keep_the_request_start() -> None:
    model = _run(
        *(_call("fetch", page, page=page) for page in range(12)), AIMessage("Done.")
    )

    seen = [_results(request) for request in model.requests]
    whole = [f"page {page}" for page in range(12)]
    assert seen[:6] == [whole[:count] for count in range(6)]
    # Past the trigger the oldest results are cleared down to the target,
    # keeping the last two the model saw and the one it has not seen yet,
    # and the next requests clear nothing more until it is passed again.
    first = ["cleared"] * 3
    assert seen[6:10] == [[*first, *whole[3:count]] for count in range(6, 10)]
    second = ["cleared"] * 7
    assert seen[10:] == [[*second, *whole[7:count]] for count in range(10, 13)]
    # Between batches each request starts with all of the one before it.
    for earlier, later in zip(model.requests[6:9], model.requests[7:10], strict=True):
        assert later[: len(earlier)] == earlier


@pytest.mark.usefixtures("low_trigger")
def test_short_results_and_tool_calls_stay_whole() -> None:
    long_note = "y" * RESULT_CHARS
    model = _run(
        _call("note", 0, text=long_note),
        *(_call("fetch", page, page=page) for page in range(1, 7)),
        AIMessage("Done."),
    )

    last = model.requests[-1]
    assert _results(last)[0] == "Noted."
    assert "cleared" in _results(last)
    calls = [message for message in last if isinstance(message, AIMessage)]
    assert calls[0].tool_calls[0]["args"] == {"text": long_note}


@pytest.mark.usefixtures("low_trigger")
def test_the_agent_state_keeps_every_result_whole() -> None:
    seen: list[AgentProgress] = []

    with pytest.raises(StepLimitError) as raised:
        _run(
            *(_call("fetch", page, page=page) for page in range(9)),
            max_steps=16,
            on_progress=seen.append,
        )

    results = [
        message for message in raised.value.messages if isinstance(message, ToolMessage)
    ]
    assert all(PLACEHOLDER not in str(message.content) for message in results)
    assert len(results) == 8
    assert "page 0 xxx" in agent.transcript(raised.value.messages, 100_000)
    assert seen[-1].tool_calls[0] == {"tool": "fetch", "page": 0, "turn": 1}


def test_a_conversation_under_the_trigger_is_sent_unchanged() -> None:
    model = _run(
        *(_call("fetch", page, page=page) for page in range(9)), AIMessage("Done.")
    )

    assert all("cleared" not in _results(request) for request in model.requests)


@pytest.mark.usefixtures("low_trigger")
def test_a_request_that_stays_over_the_target_is_still_cleared_in_batches() -> None:
    model = RequestRecordingModel(
        responses=[
            *(_call("fetch", page, page=page) for page in range(14)),
            AIMessage("Done."),
        ],
        requests=[],
    )
    agent.run_agent(
        name="test",
        model=model,
        # The prompt alone is past the target.
        system_prompt="z" * 8_000,
        tools=[fetch],
        request="Do it.",
        max_steps=40,
        max_seconds=60,
        on_progress=lambda progress: None,
    )

    cleared = [_results(request).count("cleared") for request in model.requests]
    assert cleared == [0] * 6 + [3] * 4 + [7] * 4 + [11]

"""Clear old tool results from an agent's model requests as its conversation grows.

Every model request resends the whole conversation, so without this the
results of every file read and command would stay in it to the end. Prompt
caches match on an unchanged start of the request, so results are cleared in
rare batches: once a request passes `TRIGGER_TOKENS`, the oldest results are
cleared until it is back under `TARGET_TOKENS`, and the requests after it
keep exactly the same cleared start until the trigger is passed again.

Only what is sent to the model changes: the agent's state, which the log,
the step limit's transcript, and the tool call summaries read, keeps every
result whole, and tool calls keep their arguments.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, ToolMessage
from langchain_core.messages.utils import count_tokens_approximately

# A request past this many tokens has its oldest results cleared.
TRIGGER_TOKENS = 80_000
# Clearing stops once the request is back under this many tokens.
TARGET_TOKENS = 30_000
# The latest results are never cleared, nor any the model has not seen yet.
KEPT_RESULTS = 4
# Shorter results cost little and say what a call did, such as "Recorded.".
MIN_CLEARED_CHARS = 1_000

PLACEHOLDER = (
    "[This tool result was removed to save space. If you still need it, "
    "call the tool again, for example to read the file again.]"
)


def _tokens(messages: Sequence[BaseMessage]) -> int:
    """Estimate tokens from characters, without asking the provider."""
    return count_tokens_approximately(messages)


class ClearOldToolResults(AgentMiddleware[Any, Any, Any]):
    """Replace old tool results with `PLACEHOLDER` in the requests of one run.

    It remembers which results it cleared, so make a new one for each run.
    """

    def __init__(
        self,
        *,
        trigger: int = TRIGGER_TOKENS,
        target: int = TARGET_TOKENS,
        kept: int = KEPT_RESULTS,
    ) -> None:
        super().__init__()
        self._trigger = trigger
        self._target = target
        self._kept = kept
        self._next_trigger = trigger
        self._cleared: set[str] = set()

    def wrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], ModelResponse[Any]],
    ) -> ModelResponse[Any] | AIMessage:
        messages = self._edited(request.messages)
        system = [request.system_message] if request.system_message else []
        size = _tokens([*system, *messages])
        if size > self._next_trigger:
            size = self._clear(messages, size)
            messages = self._edited(request.messages)
            # Should the rest of the request stay above the target, a batch
            # still needs the same growth as the first before it comes.
            self._next_trigger = max(self._trigger, size + self._trigger - self._target)
        return handler(request.override(messages=messages))

    def _clear(self, messages: list[AnyMessage], size: int) -> int:
        """Mark the oldest results cleared until under the target; return the size."""
        for message in self._clearable(messages):
            if size <= self._target:
                break
            size -= _tokens([message]) - _tokens([_placeholder(message)])
            self._cleared.add(message.tool_call_id)
        return size

    def _clearable(self, messages: list[AnyMessage]) -> list[ToolMessage]:
        """The results that may be cleared, oldest first."""
        answered = max(
            (
                index
                for index, message in enumerate(messages)
                if isinstance(message, AIMessage)
            ),
            default=0,
        )
        seen = [
            message
            for message in messages[:answered]
            if isinstance(message, ToolMessage)
        ]
        return [
            message
            for message in seen[: max(len(seen) - self._kept, 0)]
            if message.tool_call_id not in self._cleared
            and len(str(message.content)) >= MIN_CLEARED_CHARS
        ]

    def _edited(self, messages: Sequence[AnyMessage]) -> list[AnyMessage]:
        return [
            _placeholder(message)
            if isinstance(message, ToolMessage)
            and message.tool_call_id in self._cleared
            else message
            for message in messages
        ]


def _placeholder(message: ToolMessage) -> ToolMessage:
    """A copy of a result that keeps its call's id and name but not its content."""
    return message.model_copy(update={"content": PLACEHOLDER, "artifact": None})

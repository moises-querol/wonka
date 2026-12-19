"""LangChain model calls shared by the commands."""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import UUID

from langchain.agents import create_agent
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.callbacks.usage import get_usage_metadata_callback
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.messages.ai import UsageMetadata, add_usage
from langchain_core.outputs import ChatGeneration, LLMResult
from langchain_core.tools import BaseTool
from langgraph.errors import GraphRecursionError

from wonka.models import OutOfTimeError, check_time, counting_retries, time_limit
from wonka.providers import CACHE_WRITES
from wonka.spinner import Spinner
from wonka.tool_results import ClearOldToolResults

logger = logging.getLogger(__name__)

# Arguments left out of the log: file contents would make it huge.
_OMITTED_ARGUMENTS = {"content", "old_text", "new_text"}
_MAX_ARGUMENT_CHARS = 200
_MAX_RESULT_CHARS = 500


class CutOffError(ValueError):
    """A model's answer stopped at its output limit, so it is not whole.

    A model that falls into repeating itself runs on until the limit, and
    what it wrote by then, such as half a tool call, is no answer.
    """


def cut_off(message: BaseMessage) -> bool:
    """Whether a model's answer ended at its output limit, in any API's terms."""
    metadata = message.response_metadata
    return (
        metadata.get("status") == "incomplete"  # OpenAI Responses
        or metadata.get("finish_reason") == "length"  # OpenAI Chat Completions
        or metadata.get("stop_reason") == "max_tokens"  # Anthropic
    )


class StepLimitError(Exception):
    """An agent used all of its steps before it finished.

    `messages` holds its conversation so far, starting with the request.
    """

    def __init__(self, message: str, messages: Sequence[BaseMessage] = ()) -> None:
        super().__init__(message)
        self.messages = list(messages)


class TimeLimitError(StepLimitError):
    """An agent ran out of time before it finished, as `StepLimitError` says."""


class _Deadline(BaseCallbackHandler):
    """Check the agent's time limit as each model call starts and streams.

    The model's HTTP client checks it too, between any two reads, for models
    built by `ModelFactory`; this covers every other model.
    """

    raise_error = True

    def on_chat_model_start(self, *args: Any, **kwargs: Any) -> None:
        check_time()

    def on_llm_new_token(self, *args: Any, **kwargs: Any) -> None:
        check_time()


class _RequestLog(BaseCallbackHandler):
    """Record each model request of an agent: its tokens and time, or its failure.

    A retried request is one record. Tokens a provider reports only at the end
    of an answer are unknown for one that fails, so a failure records none.
    """

    def __init__(self) -> None:
        self.records: list[dict[str, object]] = []
        self._started: dict[UUID, float] = {}

    def on_chat_model_start(self, *args: Any, run_id: UUID, **kwargs: Any) -> None:
        self._started[run_id] = time.monotonic()

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        self.records.append({**_request_tokens(response), **self._timed(run_id)})

    def on_llm_error(
        self, error: BaseException, *, run_id: UUID, **kwargs: Any
    ) -> None:
        self.records.append({"failed": type(error).__name__, **self._timed(run_id)})

    def _timed(self, run_id: UUID) -> dict[str, object]:
        """How long the request that just ended took, and when that was."""
        return {
            "seconds": round(time.monotonic() - self._started.pop(run_id), 1),
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
        }


def _request_tokens(response: LLMResult) -> dict[str, int]:
    """A request's tokens by kind, leaving out those it had none of."""
    generation = response.generations[0][0] if response.generations else None
    message = generation.message if isinstance(generation, ChatGeneration) else None
    usage = getattr(message, "usage_metadata", None) or {}
    details = usage.get("input_token_details") or {}
    tokens = {
        "input": usage.get("input_tokens", 0),
        "output": usage.get("output_tokens", 0),
        "cache_read": details.get("cache_read", 0),
        "cache_write": sum(details.get(kind) or 0 for kind in CACHE_WRITES),
        "reasoning": (usage.get("output_token_details") or {}).get("reasoning", 0),
    }
    return {kind: count for kind, count in tokens.items() if count}


# The limits that can stop an agent before it finishes.
AgentLimit = Literal["steps", "time"]


@dataclass(frozen=True)
class AgentProgress:
    """What an agent has done so far in one run."""

    tool_calls: list[dict[str, object]]
    usage: dict[str, object]
    limit: AgentLimit | None = None
    """The limit that stopped the agent, once one has."""
    requests: list[dict[str, object]] = field(default_factory=list)
    """Each model request so far, as `_RequestLog` records it."""
    retries: int = 0
    """How many requests were tried again because the provider failed."""


def _messages(state: object) -> list[BaseMessage]:
    return state.get("messages", []) if isinstance(state, dict) else []


def _tool_calls(
    state: object, counted: Collection[str] = ()
) -> list[dict[str, object]]:
    """Summarise the tool calls made so far, without the content they carried.

    The calls of a `counted` tool are summed up in one entry, in the place of
    its first call, since the caller records what they carried itself. Every
    other call says which of the agent's turns asked for it, and whether it
    failed once its result is in.
    """
    calls: list[dict[str, object]] = []
    totals: dict[str, dict[str, object]] = {}
    counts: Counter[str] = Counter()
    turn = 0
    asked: dict[object, dict[str, object]] = {}
    for message in _messages(state):
        if isinstance(message, ToolMessage):
            if message.status == "error" and message.tool_call_id in asked:
                asked[message.tool_call_id]["error"] = True
            continue
        turn_calls = getattr(message, "tool_calls", None) or []
        if turn_calls:
            turn += 1
            asked = {}
        for call in turn_calls:
            if call["name"] in counted:
                if call["name"] not in totals:
                    totals[call["name"]] = {"tool": call["name"]}
                    calls.append(totals[call["name"]])
                counts[call["name"]] += 1
                continue
            summary = {**_summary(call), "turn": turn}
            calls.append(summary)
            asked[call.get("id")] = summary
    for name, total in totals.items():
        total["calls"] = counts[name]
    return calls


def _summary(call: Mapping[str, object]) -> dict[str, object]:
    """A tool call's name and arguments, without the content it carried."""
    summary: dict[str, object] = {"tool": call["name"]}
    for name, value in cast(Mapping[str, object], call.get("args", {})).items():
        if name in _OMITTED_ARGUMENTS:
            continue
        if isinstance(value, str):
            value = value[:_MAX_ARGUMENT_CHARS]
        summary[name] = value
    return summary


def transcript(messages: Sequence[BaseMessage], max_chars: int) -> str:
    """Render an agent's conversation after its request as plain text.

    Tool calls lose the content they carried and tool results are cut short;
    the oldest turns are dropped first to keep within `max_chars`.
    """
    turns: list[str] = []
    for message in messages[1:]:
        if isinstance(message, AIMessage):
            if message.text:
                turns.append(f"Agent: {message.text}")
            turns.extend(
                f"Tool call: {_describe(_summary(call))}" for call in message.tool_calls
            )
        elif isinstance(message, ToolMessage):
            turns.append(f"Tool result: {str(message.text)[:_MAX_RESULT_CHARS]}")
    kept: list[str] = []
    size = 0
    for turn in reversed(turns):
        size += len(turn) + 1
        if size > max_chars:
            break
        kept.append(turn)
    return "\n".join(reversed(kept))


def combined_usage(*usages: Mapping[str, object]) -> dict[str, object]:
    """Add up token usage recorded per model, as `run_agent` reports it."""
    total: dict[str, UsageMetadata] = {}
    for usage in usages:
        for model, counts in usage.items():
            total[model] = add_usage(total.get(model), cast(UsageMetadata, counts))
    return dict(total)


def _awaits_model(state: object) -> bool:
    """Whether the agent's next step is a model request rather than its tools."""
    messages = _messages(state)
    return bool(messages) and not isinstance(messages[-1], AIMessage)


def _final_message(state: object) -> str:
    messages = _messages(state)
    return str(messages[-1].text) if messages else ""


def _describe(call: dict[str, object]) -> str:
    arguments = ", ".join(
        f"{name}={value!r}"
        for name, value in call.items()
        if name not in ("tool", "turn", "error")
    )
    return f"{call['tool']}({arguments})"


def step_budget(max_steps: int) -> str:
    """Tell an agent how many turns its step limit leaves it.

    A turn that calls tools takes two steps, and the final message one more
    that must stay below the limit.
    """
    return (
        f"Your limit is {max_steps} steps: at most {(max_steps - 2) // 2} turns "
        "that call tools, then your final message. Plan the work to fit, and keep "
        "your last turns for the final checks you were asked to run, if any."
    )


def run_agent(
    *,
    name: str,
    model: BaseChatModel,
    system_prompt: str,
    tools: Sequence[BaseTool],
    request: str,
    max_steps: int,
    max_seconds: int,
    on_progress: Callable[[AgentProgress], None],
    unlogged_tools: Collection[str] = (),
) -> str:
    """Run a tool-calling agent on one request and return its final message.

    `name` says which agent this is in the debug log, and `unlogged_tools`
    names tools whose calls it leaves out, for a caller that reports them
    itself; the reported tool calls only count them.

    `max_steps` is passed unchanged as the agent graph's step limit, and the
    system prompt ends with `step_budget`, so the agent knows its limit. A
    model decision is one step and running the tool calls it asked for is
    another, and the agent must finish before it reaches the limit; otherwise
    `StepLimitError` is raised, holding the conversation so far. An agent
    still running after `max_seconds` is stopped, even in the middle of a
    model's answer, with `TimeLimitError`, which holds the same. An answer
    cut off at the model's output limit raises `CutOffError` before any tool
    call it holds runs.

    Old tool results are cleared from the model's requests once the
    conversation grows large, as `ClearOldToolResults` does; the state, and
    so the conversation a `StepLimitError` holds, keeps them whole.

    `on_progress` receives the tool calls, token usage, and model requests so
    far after every step, and once more when the agent stops, including when it
    stops with an error.
    """
    agent = create_agent(
        model=model,
        tools=list(tools),
        system_prompt=f"{system_prompt}\n\n{step_budget(max_steps)}",
        middleware=[ClearOldToolResults()],
    )
    logger.info("Started the %s agent with a limit of %d steps", name, max_steps)
    state: object = None
    logged = 0
    # The stream yields the request first, then the state after each step.
    taken = -1
    limit: AgentLimit | None = None
    requests = _RequestLog()
    with (
        get_usage_metadata_callback() as usage,
        Spinner(f"{name} agent: thinking") as spinner,
        time_limit(max_seconds),
        counting_retries() as retried,
    ):
        try:
            for state in agent.stream(
                {"messages": [{"role": "user", "content": request}]},
                {
                    "recursion_limit": max_steps,
                    # A turn's tool calls share one clone, so they run in order.
                    "max_concurrency": 1,
                    "callbacks": [_Deadline(), requests],
                },
                stream_mode="values",
            ):
                spinner.stop()
                taken += 1
                calls = _tool_calls(state, unlogged_tools)
                for call in calls[logged:]:
                    if call["tool"] not in unlogged_tools:
                        logger.debug("%s agent: %s", name, _describe(call))
                logged = len(calls)
                on_progress(
                    AgentProgress(
                        calls,
                        dict(usage.usage_metadata),
                        requests=list(requests.records),
                        retries=retried.retries,
                    )
                )
                messages = _messages(state)
                if messages and cut_off(messages[-1]):
                    logger.debug("%s agent: answer cut off", name)
                    raise CutOffError(
                        f"The {name} agent's answer was cut off at the model's "
                        "output limit, most likely because the model repeated "
                        "itself, so it was not used. Run the command again, or "
                        "raise max_output_tokens in the profile if a whole "
                        "answer needs more."
                    )
                if _awaits_model(state):
                    spinner.label = (
                        f"{name} agent: step {taken + 1} of {max_steps}, thinking"
                    )
                    spinner.start()
        except GraphRecursionError as error:
            logger.debug("%s agent: reached its step limit", name)
            limit = "steps"
            raise StepLimitError(
                f"The agent reached its limit of {max_steps} steps.", _messages(state)
            ) from error
        except OutOfTimeError as error:
            logger.debug("%s agent: reached its time limit", name)
            limit = "time"
            raise TimeLimitError(
                f"The agent reached its time limit of {max_seconds} seconds.",
                _messages(state),
            ) from error
        finally:
            on_progress(
                AgentProgress(
                    _tool_calls(state, unlogged_tools),
                    dict(usage.usage_metadata),
                    limit,
                    list(requests.records),
                    retried.retries,
                )
            )
    logger.debug(
        "Finished the %s agent after %d tool calls; token usage %s",
        name,
        logged,
        dict(usage.usage_metadata),
    )
    return _final_message(state)


def complete(
    *, model: BaseChatModel, system_prompt: str, request: str
) -> tuple[str, dict[str, object]]:
    """Make one model call without tools; return its text and token usage."""
    with get_usage_metadata_callback() as usage, Spinner("thinking") as spinner:
        spinner.start()
        response = model.invoke([("system", system_prompt), ("user", request)])
    return str(response.text), dict(usage.usage_metadata)

"""What a command that calls a model says when a model call or agent run fails.

A command module that runs a model wraps its `run` in `explained`, so the CLI
catches only `ModelCallError` and never imports a model SDK itself.
"""

from __future__ import annotations

import argparse
import functools
from collections.abc import Callable

import anthropic
import openai
from langchain_anthropic.chat_models import AnthropicInvalidRequestError
from langchain_core.exceptions import (
    ModelAPIError,
    ModelAuthenticationError,
    ModelConnectionError,
    ModelError,
    ModelNotFoundError,
    ModelPermissionDeniedError,
    ModelRateLimitError,
    ModelTimeoutError,
)

from wonka.agent import StepLimitError, TimeLimitError
from wonka.models import is_out_of_credit
from wonka.providers import ModelCallError

_OUT_OF_CREDIT = (
    "The model provider account is out of credit. Top up its balance or switch "
    "to another model in the config file."
)

Command = Callable[[argparse.Namespace], int]


def message(error: Exception) -> str | None:
    """Say what went wrong and what to do, or None for an error of another kind.

    The checks run in order, the more specific first.
    """
    if isinstance(error, ModelNotFoundError):
        return (
            f"A model is unavailable: {error}. Set WONKA_MODEL or the models "
            "of the config file to models available to the provider accounts."
        )
    if isinstance(error, ModelRateLimitError):
        if is_out_of_credit(error):
            return _OUT_OF_CREDIT
        return (
            "Model provider rejected the request. Check rate limits, available "
            "credits, billing settings, and model configuration. Purchase credits "
            "if needed."
        )
    if isinstance(error, AnthropicInvalidRequestError):
        if "credit balance" in str(error):
            return (
                "Anthropic credit balance is too low. Purchase credits or "
                "upgrade your Anthropic plan."
            )
        return f"Anthropic rejected the request: {error}"
    if isinstance(error, (ModelAuthenticationError, ModelPermissionDeniedError)):
        return (
            "The model provider rejected the API key. Check the key of the "
            "configured model in .env."
        )
    if isinstance(error, ModelTimeoutError):
        return (
            "The model did not answer within its time limit. Run the command "
            "again, or raise timeout_seconds in the config file if it keeps "
            "happening."
        )
    if isinstance(error, (ModelConnectionError, ModelAPIError)):
        return (
            f"The model provider is unavailable: {error}. Run the command "
            "again; `apply` continues from where it stopped."
        )
    if isinstance(error, ModelError):
        return f"The model request failed: {error}"
    # LangChain leaves a status it does not classify, such as DeepSeek's 402
    # for a spent balance, as the provider SDK raised it. A refusal sent in a
    # stream has no status, so it is an `openai.APIError`.
    if isinstance(error, (anthropic.APIStatusError, openai.APIError)):
        if is_out_of_credit(error):
            return _OUT_OF_CREDIT
        return f"The model provider rejected the request: {error}"
    if isinstance(error, TimeLimitError):
        return (
            "The agent ran out of time before finishing. Run the command "
            "again, or raise agent_timeout_seconds in [apply] of the config "
            "file to allow more."
        )
    if isinstance(error, StepLimitError):
        return (
            "The agent used all of its steps before finishing. Raise "
            "its role's limit in [max_agent_steps] in the config file to allow "
            "more."
        )
    return None


def explained(run: Command) -> Command:
    """Raise a model or agent failure of `run` as `ModelCallError`, with its message."""

    @functools.wraps(run)
    def wrapped(args: argparse.Namespace) -> int:
        try:
            return run(args)
        except Exception as error:
            said = message(error)
            if said is None:
                raise
            raise ModelCallError(said) from error

    return wrapped

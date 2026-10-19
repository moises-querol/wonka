"""Environment-backed settings shared by the commands."""

from __future__ import annotations

import os
from pathlib import Path

from langchain_core.language_models import BaseChatModel

from wonka.models import ModelFactory


def setting(name: str, default: str) -> str:
    """Read a setting, treating an empty value (as in .env.example) as unset."""
    return os.getenv(name) or default


def model_name() -> str:
    return setting("WONKA_MODEL", "gpt-5.6-Terra")


def review_model_name() -> str:
    """Return the review agent's model; the main model unless set otherwise."""
    return setting("WONKA_REVIEW_MODEL", model_name())


def create_review_model() -> BaseChatModel:
    return create_model(review_model_name())


def create_model(name: str | None = None) -> BaseChatModel:
    return ModelFactory.create(
        name or model_name(),
        setting("WONKA_REASONING_EFFORT", "medium"),
        int(setting("WONKA_MODEL_TIMEOUT_SECONDS", "120")),
    )


def max_agent_steps() -> int:
    """Return the steps one agent run may take."""
    return int(setting("WONKA_MAX_AGENT_STEPS", "20"))


def max_rounds() -> int:
    """Return the implement, test, and review rounds one `implement` call may take."""
    return int(setting("WONKA_MAX_ROUNDS", "3"))


def command_timeout() -> int:
    return int(setting("WONKA_COMMAND_TIMEOUT_SECONDS", "300"))


def prefix() -> str:
    """Return what the names of Wonka's branches start with.

    Wonka rebases and force-pushes the branches under it, so it only reuses a
    branch that carries it.
    """
    return setting("WONKA_PREFIX", "wonka/")


def label() -> str:
    """Return the label that marks the issues `work` takes on."""
    return setting("WONKA_LABEL", "wonka")


def workspace_root() -> Path:
    """Return the folder that holds one sub-folder per issue."""
    return Path(setting("WONKA_WORKSPACE", "~/.wonka/workspace")).expanduser().resolve()


def prompts_root() -> Path:
    """Return the folder whose files replace the packaged prompts of the same name."""
    return Path(setting("WONKA_PROMPTS", "~/.wonka/prompts")).expanduser().resolve()

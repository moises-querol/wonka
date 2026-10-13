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


def create_model() -> BaseChatModel:
    return ModelFactory.create(
        model_name(),
        setting("WONKA_REASONING_EFFORT", "medium"),
        int(setting("WONKA_MODEL_TIMEOUT_SECONDS", "120")),
    )


def max_iterations() -> int:
    """Return the model decisions one agent run may take."""
    return int(setting("WONKA_MAX_ITERATIONS", "5"))


def command_timeout() -> int:
    return int(setting("WONKA_COMMAND_TIMEOUT_SECONDS", "300"))


def workspace_root() -> Path:
    """Return the folder that holds one sub-folder per issue."""
    return Path(setting("WONKA_WORKSPACE", "~/.wonka/workspace")).expanduser().resolve()

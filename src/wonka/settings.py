"""Environment-backed settings shared by the commands."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Literal, TypeVar, get_args

from wonka import bot
from wonka.config import ROLES, Config, Role, load_config
from wonka.git import Account, AppError, GitHubApp, UserAccount
from wonka.models import ModelSettings


def setting(name: str, default: str) -> str:
    """Read a setting, treating an empty value (as in .env.example) as unset."""
    return os.getenv(name) or default


DEFAULT_MODEL = "gpt-5.6-Terra"
T = TypeVar("T")
DraftMode = Literal["until-green", "always", "never"]


def config() -> Config:
    """Read the config file named by `WONKA_CONFIG`, or the default one if any."""
    explicit = os.getenv("WONKA_CONFIG")
    path = Path(explicit or "~/.wonka/config.toml").expanduser()
    return load_config(path, required=bool(explicit))


def _first_set(*values: T | None) -> T:
    return next(value for value in values if value is not None)


def _role_settings(config: Config, role: str) -> ModelSettings:
    """Resolve a role's model, then each setting from role, model, environment.

    `WONKA_REVIEW_MODEL` replaces the review role's model. Every other role
    without a model of its own uses `WONKA_MODEL`, else `[default]`.
    """
    entry = config.roles.get(role, Role())
    review_model = os.getenv("WONKA_REVIEW_MODEL") if role == "review" else None
    if review_model:
        choice = config.choose(review_model)
    elif entry.model:
        choice = entry.model
    elif main_model := os.getenv("WONKA_MODEL"):
        choice = config.choose(main_model)
    else:
        choice = config.default or config.choose(DEFAULT_MODEL)
    role_values, model_values = entry.overrides, choice.overrides
    effort = _first_set(
        role_values.reasoning_effort,
        model_values.reasoning_effort,
        setting("WONKA_REASONING_EFFORT", "medium"),
    )
    return ModelSettings(
        provider=choice.provider,
        model=choice.model,
        reasoning_effort=effort if isinstance(effort, str) else None,
        timeout=int(
            _first_set(
                role_values.timeout_seconds,
                model_values.timeout_seconds,
                setting("WONKA_MODEL_TIMEOUT_SECONDS", "120"),
            )
        ),
        max_agent_steps=int(
            _first_set(
                role_values.max_agent_steps,
                model_values.max_agent_steps,
                setting("WONKA_MAX_AGENT_STEPS", "20"),
            )
        ),
    )


def model_settings(roles: Sequence[str] = ROLES) -> dict[str, ModelSettings]:
    """Return the model settings of each role, reading the config file once."""
    loaded = config()
    return {role: _role_settings(loaded, role) for role in roles}


def github_account() -> Account:
    """Return the GitHub App when both of its settings are set, else the user."""
    app_id = setting("WONKA_APP_ID", "")
    key_file = setting("WONKA_APP_KEY_FILE", "")
    if not app_id and not key_file:
        return UserAccount(bot.IDENTITY)
    if not app_id or not key_file:
        missing = "WONKA_APP_KEY_FILE" if app_id else "WONKA_APP_ID"
        raise AppError(
            f"{missing} is required too: a GitHub App needs WONKA_APP_ID and "
            "WONKA_APP_KEY_FILE."
        )
    return GitHubApp(app_id, Path(key_file).expanduser())


def max_rounds() -> int:
    """Return the implement, test, and review rounds one `implement` call may take."""
    return int(setting("WONKA_MAX_ROUNDS", "5"))


def draft_mode() -> DraftMode:
    """Return when Wonka's pull requests are drafts.

    `until-green` keeps one a draft until its checks pass, `always` leaves it
    to people to mark ready, and `never` opens it ready for review.
    """
    mode = setting("WONKA_DRAFT", "until-green")
    for choice in get_args(DraftMode):
        if mode == choice:
            return choice
    raise ValueError(
        f"WONKA_DRAFT is {mode!r}; it must be one of {', '.join(get_args(DraftMode))}."
    )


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

"""Settings shared by the commands, read from the config file.

Only the config file's path, the model override `WONKA_MODEL`, and secrets
come from the environment.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from contextvars import ContextVar, Token
from fnmatch import fnmatchcase
from pathlib import Path

from dotenv import dotenv_values

from wonka import bot
from wonka.config import (
    ROLES,
    YOLO,
    AutoMerge,
    Config,
    DraftMode,
    RepositorySettings,
    ResolveThreads,
    ToolchainImage,
)
from wonka.config_file import load_config
from wonka.git import (
    READ_CHECK_CONTEXT,
    Account,
    GitHubApp,
    GitHubHost,
    Trust,
    UpdateMethod,
    UserAccount,
)
from wonka.models import ModelSettings

DEFAULT_MODEL = "gpt-5.6-Terra"


def config_path() -> Path:
    return Path(os.getenv("WONKA_CONFIG") or "~/.wonka/config.toml").expanduser()


def home_env_path() -> Path:
    """Return `~/.wonka/.env`, where `wonka setup` writes the provider keys.

    Wonka loads it after the nearer `.env`, so a nearer file or a variable of
    the environment still wins.
    """
    return Path("~/.wonka/.env").expanduser()


def load_home_env() -> None:
    """Load `~/.wonka/.env` without replacing a value the environment holds.

    The environment and the nearer `.env` are read first and win; a variable
    they leave empty, as `.env.example` leaves every key, takes the home
    file's value. An empty entry of the home file sets nothing.
    """
    for name, value in dotenv_values(home_env_path()).items():
        if value and not os.getenv(name):
            os.environ[name] = value


def github_host() -> GitHubHost:
    """Return the GitHub host of `[github]` `url`, github.com by default."""
    return config().github.host


def config() -> Config:
    """Read the config file named by `WONKA_CONFIG`, or the default one if any."""
    return load_config(config_path(), required=bool(os.getenv("WONKA_CONFIG")))


def _role_settings(config: Config, role: str) -> ModelSettings:
    """Resolve the profile a role runs and its step limit.

    A role not listed in `[roles]` runs `WONKA_MODEL`, else `default` in
    `[roles]`, else DEFAULT_MODEL.
    """
    profile = config.roles.get(role)
    if profile is None:
        main_model = os.getenv("WONKA_MODEL")
        if main_model:
            profile = config.choose(main_model)
        else:
            profile = config.roles.get("default") or config.choose(DEFAULT_MODEL)
    return ModelSettings(
        provider=profile.provider,
        model=profile.model,
        reasoning_effort=profile.effort(),
        timeout=profile.timeout_seconds,
        max_agent_steps=config.steps(role),
        max_retries=profile.max_retries,
        max_output_tokens=profile.max_output_tokens
        or profile.provider.max_output_tokens,
        profile=profile.name,
    )


def model_settings(roles: Sequence[str] = ROLES) -> dict[str, ModelSettings]:
    """Return the model settings of each role, reading the config file once."""
    loaded = config()
    return {role: _role_settings(loaded, role) for role in roles}


def github_account() -> Account:
    """Return the GitHub App of `[github]` when it names one, else the user."""
    github = config().github
    app = github.app
    if app is None:
        return UserAccount(bot.identity(github.commit_email_domain), github.host)
    return GitHubApp(app.app_id, app.key_file, host=github.host)


def max_rounds() -> int:
    """Return the implement, test, and review rounds one `apply` call may take."""
    return config().apply.max_rounds


def max_opened_issues() -> int:
    """Return how many issues the agents may have Wonka open in one run."""
    return config().apply.max_opened_issues


def max_tokens_per_repository_per_day() -> int | None:
    """Return the tokens issues changing one repository may spend a UTC day."""
    return config().budget.max_tokens_per_repository_per_day


def draft_mode() -> DraftMode:
    """Return when Wonka's pull requests are drafts."""
    return config().github.draft


_yolo: ContextVar[bool] = ContextVar("yolo", default=False)


def set_yolo(enabled: bool) -> Token[bool]:
    """Have `auto_merge` return `yolo` while `enabled`, as `work --yolo` asks."""
    return _yolo.set(enabled)


def reset_yolo(token: Token[bool]) -> None:
    """Go back to the `auto_merge` of the config file, as before `set_yolo`."""
    _yolo.reset(token)


def squash_on_ready() -> bool:
    """Return whether Wonka's commits are squashed when a draft is marked ready."""
    return config().github.squash


def auto_merge() -> AutoMerge:
    """Return the largest measured size Wonka squash-merges, `yolo`, or `never`."""
    if _yolo.get():
        return YOLO
    return config().github.auto_merge


def read_check() -> bool:
    """Return whether a person must reply with a hidden word before Wonka goes on."""
    return config().github.read_check


def command_timeout() -> int:
    return config().apply.command_timeout_seconds


def agent_timeout() -> int:
    """Return how many seconds one agent may run: a plan, or a round's agent."""
    return config().apply.agent_timeout_seconds


def prefix() -> str:
    """Return what the names of Wonka's branches start with.

    Wonka rebases and force-pushes the branches under it, so it only reuses a
    branch that carries it.
    """
    return config().github.branch_prefix


def base_branch() -> str | None:
    """Return the branch work starts from, or None for the default branch."""
    return config().github.base_branch


def branch_update() -> UpdateMethod:
    """Return how a branch behind the base branch catches up with it."""
    return config().github.branch_update


def is_skipped_check(name: str) -> bool:
    """Whether a check counts for nothing when Wonka judges a commit.

    Those are Wonka's own read check status and the CI checks `[github]`
    `skip_checks` names.
    """
    return name == READ_CHECK_CONTEXT or any(
        fnmatchcase(name, skipped) for skipped in skipped_checks()
    )


def skipped_checks() -> tuple[str, ...]:
    """Return the names of CI checks Wonka ignores; each may use `*` wildcards."""
    return config().github.skip_checks


def trust() -> Trust:
    """Return whose comments on issues and pull requests are read."""
    github = config().github
    return Trust(
        frozenset(github.trusted_associations), frozenset(github.trusted_logins)
    )


def resolve_threads() -> ResolveThreads:
    """Return whose threads Wonka resolves after changing code for them."""
    return config().github.resolve_threads


def max_bot_runs() -> int:
    """Return the runs in a row bots' comments may start before they are ignored."""
    return config().github.max_bot_runs


def max_open_pull_requests() -> int:
    """Return how many of Wonka's pull requests `work` leaves open."""
    return config().github.max_open_pull_requests


def label() -> str:
    """Return the label that marks the issues `work` takes on."""
    return config().github.label


def status_label_prefix() -> str:
    """Return what the labels of an issue waiting for a person start with."""
    return config().github.status_label_prefix


def organisation() -> str | None:
    """Return the owner whose issues `work` searches without a repository."""
    return config().github.org


def github_repositories() -> tuple[str, ...]:
    """Return the repositories `work` takes without one given, in order."""
    return config().github.repositories


def repositories() -> Mapping[str, RepositorySettings]:
    """Return each repository's toolchain overrides, keyed by its slug."""
    return config().repositories


def code_repositories() -> tuple[str, ...]:
    """Return the repositories issues may change instead of their own."""
    return config().github.code_repositories


def serve_address() -> tuple[str, int]:
    """Return the host and port `wonka serve` listens on."""
    serve = config().serve
    return serve.host, serve.port


def serve_workers() -> int:
    """Return how many issues `wonka serve` takes steps for at once."""
    return config().serve.workers


def serve_shutdown_seconds() -> int:
    """Return how long running steps get to finish once `wonka serve` stops."""
    return config().serve.shutdown_seconds


def toolchain_image(name: str) -> ToolchainImage:
    """Return the image of `[toolchains.<name>]`, with the keys the file sets.

    The shipped defaults give every key the file leaves out.
    """
    return config().toolchains[name]


def configured_images() -> list[str]:
    """Return every image the config names: each toolchain's and repository's.

    An image may still hold `{version}` in its tag.
    """
    loaded = config()
    toolchains = [toolchain.image for toolchain in loaded.toolchains.values()]
    repositories = [
        section.image for section in loaded.repositories.values() if section.image
    ]
    return [*toolchains, *repositories]


def workspace_root() -> Path:
    """Return the folder that holds one sub-folder per issue."""
    return config().paths.workspace


def prompts_root() -> Path:
    """Return the folder whose files replace the packaged prompts of the same name."""
    return config().paths.prompts

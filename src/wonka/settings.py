"""Settings shared by the commands, read from the config file.

Only the config file's path, the model override `WONKA_MODEL`, and secrets
come from the environment; `--profile` sets the profile of every role.
Within `repository_scope`, a target repository's `.wonka.yaml`, once
`use_repository` gives it, replaces the settings it owns and lowers the ones
the operator limits.
"""

from __future__ import annotations

import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import Path

from dotenv import dotenv_values

from wonka import bot
from wonka.config import (
    AUTO_MERGE_ORDER,
    ROLES,
    YOLO,
    AutoMerge,
    Config,
    DependencySettings,
    DraftMode,
    Profile,
    RepositoryFile,
    RepositorySettings,
    ResolveThreads,
    RetentionSettings,
    ToolchainImage,
)
from wonka.config_file import ConfigError, load_config
from wonka.git import (
    Account,
    Forge,
    Host,
    IssueReference,
    Trust,
    UpdateMethod,
)
from wonka.git.forge import account, build
from wonka.providers import ModelSettings
from wonka.store import DATABASE, Store, open_store
from wonka.workspace.issue import IssueWorkspace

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


def code_host() -> Host:
    """Return the code host of `[github]` `url`, the default host otherwise."""
    return config().github.host


def config() -> Config:
    """Read the config file named by `WONKA_CONFIG`, or the default one if any."""
    return load_config(config_path(), required=bool(os.getenv("WONKA_CONFIG")))


_profile: ContextVar[str | None] = ContextVar("profile", default=None)


def set_profile(name: str | None) -> Token[str | None]:
    """Have every role run the profile `name` while set, as `--profile` asks."""
    return _profile.set(name)


def reset_profile(token: Token[str | None]) -> None:
    """Go back to the profiles of `[roles]`, as before `set_profile`."""
    _profile.reset(token)


def _chosen_profile(config: Config, name: str) -> Profile:
    """Return the profile `--profile` names; only a profile's name is taken."""
    profile = config.profiles.get(name)
    if profile is None:
        raise ConfigError(f"--profile {name}: no profile of that name in profiles/.")
    return profile


def _role_settings(config: Config, role: str) -> ModelSettings:
    """Resolve the profile a role runs and its step limit.

    The profile of `--profile` replaces every role's. Otherwise a role not
    listed in `[roles]` runs `WONKA_MODEL`, else `default` in `[roles]`, else
    DEFAULT_MODEL.
    """
    chosen = _profile.get()
    profile = (
        config.roles.get(role) if chosen is None else _chosen_profile(config, chosen)
    )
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
    """Return the model settings of each role, reading the config file once.

    A role the repository's file names runs that profile of the operator's.
    """
    loaded = with_repository_roles(config(), _repository.get())
    return {role: _role_settings(loaded, role) for role in roles}


def with_repository_roles(loaded: Config, file: RepositoryFile | None) -> Config:
    """Return the config with the roles a repository's file picks among its profiles.

    A profile the config no longer defines leaves the role as it was.
    """
    if file is None:
        return loaded
    picked = {
        role: loaded.profiles[name]
        for role, name in file.roles.items()
        if name in loaded.profiles
    }
    return replace(loaded, roles={**loaded.roles, **picked}) if picked else loaded


def github_account() -> Account:
    """Return the GitHub App of `[github]` when it names one, else the user."""
    github = config().github
    app = github.app
    return account(
        bot.identity(github.commit_email_domain),
        github.host,
        app_id=app.app_id if app else None,
        key_file=app.key_file if app else None,
    )


def forge() -> Forge:
    """Return the forge Wonka acts on, as `[github]`'s account acts on it."""
    return build(github_account())


def max_rounds() -> int:
    """Return the implement, test, and review rounds one `apply` call may take."""
    return config().apply.max_rounds


def max_opened_issues() -> int:
    """Return how many issues the agents may have Wonka open in one run."""
    return config().apply.max_opened_issues


def work_filed_bugs() -> bool:
    """Whether a bug issue the agent files gets the label `work` takes on."""
    return config().apply.work_filed_bugs


def max_tokens_per_repository_per_day() -> int | None:
    """Return the tokens issues changing one repository may spend a UTC day."""
    return config().budget.max_tokens_per_repository_per_day


def retention() -> RetentionSettings:
    """Return how long Wonka keeps what a finished issue leaves."""
    return config().retention


def keeps_lessons() -> bool:
    """Whether Wonka learns lessons, compiles them, and adds them to prompts."""
    return config().retention.lessons


def draft_mode() -> DraftMode:
    """Return when Wonka's pull requests are drafts."""
    file = _repository.get()
    return file.draft if file and file.draft else config().github.draft


_yolo: ContextVar[bool] = ContextVar("yolo", default=False)
# The validated `.wonka.yaml` of the repository the running step works on.
_repository: ContextVar[RepositoryFile | None] = ContextVar(
    "repository_file", default=None
)


@contextmanager
def repository_scope() -> Iterator[None]:
    """Keep what `use_repository` sets within the block, one step's.

    The block starts with the operator's settings alone, and the ones before
    it come back after it. Each step of `work` or `serve` runs in a context
    of its own, so steps on several repositories at once read their own.
    """
    token = _repository.set(None)
    try:
        yield
    finally:
        _repository.reset(token)


def use_repository(file: RepositoryFile | None) -> None:
    """Have the getters apply a repository's validated file, or none, for the step."""
    _repository.set(file)


def repository_file() -> RepositoryFile | None:
    """Return the repository file the running step applies, if any."""
    return _repository.get()


def capped_auto_merge(wanted: AutoMerge, limit: AutoMerge) -> AutoMerge:
    """Return `wanted`, or `limit` when `wanted` would merge more."""
    order = AUTO_MERGE_ORDER
    return wanted if order.index(wanted) <= order.index(limit) else limit


def set_yolo(enabled: bool) -> Token[bool]:
    """Have `auto_merge` return `yolo` while `enabled`, as `work --yolo` asks."""
    return _yolo.set(enabled)


def reset_yolo(token: Token[bool]) -> None:
    """Go back to the `auto_merge` of the config file, as before `set_yolo`."""
    _yolo.reset(token)


def squash_on_ready() -> bool:
    """Return whether Wonka's commits are squashed when a draft is marked ready."""
    file = _repository.get()
    if file and file.squash is not None:
        return file.squash
    return config().github.squash


def auto_merge() -> AutoMerge:
    """Return the largest measured size Wonka squash-merges, `yolo`, or `never`.

    The repository's file may lower the config's value, never raise it.
    """
    if _yolo.get():
        return YOLO
    operator = config().github.auto_merge
    file = _repository.get()
    if file and file.auto_merge:
        return capped_auto_merge(file.auto_merge, operator)
    return operator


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
    file = _repository.get()
    return (
        file.base_branch if file and file.base_branch else config().github.base_branch
    )


def branch_update() -> UpdateMethod:
    """Return how a branch behind the base branch catches up with it."""
    file = _repository.get()
    if file and file.branch_update:
        return file.branch_update
    return config().github.branch_update


def is_skipped_check(name: str) -> bool:
    """Whether `[github]` `skip_checks` names a CI check, so it counts for nothing."""
    return any(fnmatchcase(name, skipped) for skipped in skipped_checks())


def skipped_checks() -> tuple[str, ...]:
    """Return the names of CI checks Wonka ignores; each may use `*` wildcards.

    The repository's file replaces the config's list.
    """
    file = _repository.get()
    if file and file.skip_checks is not None:
        return file.skip_checks
    return config().github.skip_checks


def trust() -> Trust:
    """Return whose comments on issues and pull requests are read."""
    github = config().github
    return Trust(
        frozenset(github.trusted_associations), frozenset(github.trusted_logins)
    )


def resolve_threads() -> ResolveThreads:
    """Return whose threads Wonka resolves after changing code for them."""
    file = _repository.get()
    if file and file.resolve_threads:
        return file.resolve_threads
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


def sandbox_runtime() -> str | None:
    """Return the OCI runtime of `[sandbox] runtime`, or None for podman's own."""
    return config().sandbox.runtime


def dependencies() -> DependencySettings:
    """Return what `[dependencies]` asks of a package new to a repository."""
    return config().dependencies


def toolchain_image(name: str) -> ToolchainImage:
    """Return the image of `[toolchains.<name>]`, with the keys the file sets.

    The shipped defaults give every key the file leaves out.
    """
    return config().toolchains[name]


def repository_image(name: str) -> str | None:
    """Return the image the repository's file names for toolchain `name`, if any.

    It may hold `{version}`; `allowed_images` must match it once that is filled.
    """
    file = _repository.get()
    return file.images.get(name) if file else None


def allowed_images() -> tuple[str, ...]:
    """Return the patterns an image a repository's file names must match."""
    return config().allowed_images


def is_allowed_image(image: str, patterns: Sequence[str]) -> bool:
    """Whether one of the `*` wildcard patterns matches the image."""
    return any(fnmatchcase(image, pattern) for pattern in patterns)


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


def database_path() -> Path:
    """Return the configured database file: `wonka.db` in the workspace by default."""
    paths = config().paths
    return paths.database or paths.workspace / DATABASE


def issue_workspace(reference: IssueReference) -> IssueWorkspace:
    """Return the issue's folder in the configured workspace, and its store."""
    return IssueWorkspace.for_issue(workspace_root(), database_path(), reference)


def workspace_store() -> Store:
    """Return the store of the configured workspace and database."""
    return open_store(workspace_root(), database_path(), code_host())


def prompts_root() -> Path:
    """Return the folder whose files replace the packaged prompts of the same name."""
    return config().paths.prompts

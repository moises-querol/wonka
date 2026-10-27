"""The config file: providers, models, roles, and the settings of the commands."""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, get_args

from wonka.git import ASSOCIATIONS, UpdateMethod
from wonka.models import APIS, EFFORTS, Provider, builtin_providers

ROLES = (
    "plan",
    "implement",
    "review",
    "refactor",
    "rebase",
    "triage",
    "pull_request",
    "commit",
    "reply",
    "lessons",
)
# Roles that make one model call, so a step limit means nothing to them.
SINGLE_CALL_ROLES = ("triage", "pull_request", "commit", "reply", "lessons")
# Endings that keep a variable out of the environment of a clone's code.
_KEY_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET")
_SECTIONS = {"providers", "models", "default", "roles", "github", "implement", "paths"}
_PROVIDER_FIELDS = {"api", "base_url", "api_key_env"}
_SETTING_FIELDS = {
    "reasoning_effort",
    "timeout_seconds",
    "max_agent_steps",
    "max_retries",
}
_MODEL_FIELDS = {"provider", "model", "efforts", *_SETTING_FIELDS}
_ROLE_FIELDS = {"model", *_SETTING_FIELDS}
_GITHUB_FIELDS = {
    "label",
    "branch_prefix",
    "base_branch",
    "branch_update",
    "draft",
    "squash",
    "max_open_pull_requests",
    "skip_checks",
    "trusted_associations",
    "trusted_logins",
    "max_bot_runs",
    "resolve_threads",
    "app_id",
    "app_key_file",
    "commit_email_domain",
}
_DOMAIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9-]+)*")
_IMPLEMENT_FIELDS = {"max_rounds", "command_timeout_seconds"}
_PATH_FIELDS = {"workspace", "prompts"}
DraftMode = Literal["until-green", "always", "never"]
ResolveThreads = Literal["bots", "always", "never"]


class ConfigError(ValueError):
    """The config file cannot be used."""


@dataclass(frozen=True)
class Overrides:
    """Settings that replace the ones of `[default]`; None means not set.

    A `reasoning_effort` of False leaves the field out of requests.
    """

    reasoning_effort: str | Literal[False] | None = None
    timeout_seconds: int | None = None
    max_agent_steps: int | None = None
    max_retries: int | None = None


DEFAULTS = Overrides(
    reasoning_effort="medium", timeout_seconds=120, max_agent_steps=20, max_retries=0
)


@dataclass(frozen=True)
class ModelChoice:
    """A model on a provider, with the settings the config gives it."""

    provider: Provider
    model: str
    overrides: Overrides = Overrides()
    efforts: Mapping[str, str] = field(default_factory=dict)
    """The model's own names for levels of EFFORTS, over its provider's."""

    def effort(self, effort: str) -> str:
        """Translate one of EFFORTS into what this model is sent."""
        return self.efforts.get(effort) or self.provider.effort(effort)


@dataclass(frozen=True)
class Role:
    """What the config says about one agent role."""

    model: ModelChoice | None = None
    overrides: Overrides = Overrides()


@dataclass(frozen=True)
class AppCredentials:
    """A GitHub App to act as: its ID and the file of its private key."""

    app_id: str
    key_file: Path


@dataclass(frozen=True)
class GitHubSettings:
    """Which issues Wonka takes, the branches it owns, and who it acts as.

    `base_branch` is the branch work starts from and pull requests target;
    None means the repository's default branch. `branch_update` is how a
    branch behind it catches up: `rebase` or `merge`.
    `draft` is `until-green` to keep a pull request a draft until its checks
    pass, `always` to leave it to people to mark ready, or `never`.
    `squash` folds Wonka's commits into one when it marks a draft ready.
    `max_open_pull_requests` caps Wonka's open pull requests in a repository:
    at the cap, `work` starts no other issue; None means no cap.
    `skip_checks` names CI checks Wonka ignores, each may use `*` wildcards.
    Comments are read from authors whose association is in
    `trusted_associations` or whose login is in `trusted_logins`, in lower
    case. After `max_bot_runs` runs in a row started only by bots' comments,
    bots' comments on the pull request are ignored.
    `resolve_threads` says whose threads Wonka resolves once it changed code
    for them: `bots`, `always`, or `never`.
    Without `app`, Wonka acts as the owner of the `gh` token, and its commits
    use an address at `commit_email_domain` when one is set.
    """

    label: str = "wonka"
    branch_prefix: str = "wonka/"
    base_branch: str | None = None
    branch_update: UpdateMethod = "rebase"
    draft: DraftMode = "until-green"
    squash: bool = True
    max_open_pull_requests: int | None = None
    skip_checks: tuple[str, ...] = ()
    trusted_associations: tuple[str, ...] = ASSOCIATIONS
    trusted_logins: tuple[str, ...] = ()
    max_bot_runs: int = 3
    resolve_threads: ResolveThreads = "bots"
    app: AppCredentials | None = None
    commit_email_domain: str | None = None


@dataclass(frozen=True)
class ImplementSettings:
    max_rounds: int = 5
    command_timeout_seconds: int = 300


def _home_path(name: str) -> Path:
    return Path("~/.wonka", name).expanduser().resolve()


@dataclass(frozen=True)
class Paths:
    """The folder of one sub-folder per issue, and of prompts that replace ours."""

    workspace: Path = field(default_factory=lambda: _home_path("workspace"))
    prompts: Path = field(default_factory=lambda: _home_path("prompts"))


@dataclass(frozen=True)
class Config:
    providers: Mapping[str, Provider] = field(default_factory=builtin_providers)
    models: Mapping[str, ModelChoice] = field(default_factory=dict)
    default: ModelChoice | None = None
    defaults: Overrides = DEFAULTS
    roles: Mapping[str, Role] = field(default_factory=dict)
    github: GitHubSettings = GitHubSettings()
    implement: ImplementSettings = ImplementSettings()
    paths: Paths = field(default_factory=Paths)

    def find(self, reference: str) -> ModelChoice | None:
        """Look up a named model, or `<provider>:<model>` with a known provider.

        A provider's name matches exactly, else in lower case, so `OLLAMA:`
        still means Ollama as it always did.
        """
        if reference in self.models:
            return self.models[reference]
        prefix, separator, model = reference.partition(":")
        provider = self.providers.get(prefix) or self.providers.get(prefix.lower())
        if separator and model and provider:
            return ModelChoice(provider, model)
        return None

    def choose(self, reference: str) -> ModelChoice:
        """Resolve a model name from the environment, guessing its provider last.

        Names starting with `claude` go to Anthropic, `mimo-` to Xiaomi MiMo,
        `kimi-` or `moonshot-` to Moonshot AI, `deepseek-` to DeepSeek, and
        everything else to OpenAI.
        """
        found = self.find(reference)
        if found:
            return found
        lowered = reference.lower()
        if lowered.startswith("claude"):
            provider = "anthropic"
        elif lowered.startswith("mimo-"):
            provider = "mimo"
        elif lowered.startswith(("kimi-", "moonshot-")):
            provider = "moonshot"
        elif lowered.startswith("deepseek-"):
            provider = "deepseek"
        else:
            provider = "openai"
        return ModelChoice(self.providers[provider], reference)


def load_config(path: Path, required: bool) -> Config:
    """Read the config file; without one, return the built-in configuration.

    A missing file is an error only when `required` is set.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        if required:
            raise ConfigError(f"Config file {path} does not exist.") from None
        return Config()
    try:
        return _Parser(path).parse(tomllib.loads(text))
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: invalid TOML: {error}") from error


@dataclass
class _Parser:
    path: Path

    def fail(self, problem: str) -> ConfigError:
        return ConfigError(f"{self.path}: {problem}")

    def parse(self, data: dict[str, object]) -> Config:
        self.fields("the file", data, _SECTIONS)
        providers = builtin_providers()
        for name, table in self.tables("providers", data).items():
            providers[name] = self.provider(providers.get(name), name, table)
        models = {
            name: self.model(providers, name, table)
            for name, table in self.tables("models", data).items()
        }
        config = Config(providers=providers, models=models)
        default = self.table("[default]", data.get("default", {}))
        self.fields("[default]", default, {"model", *_SETTING_FIELDS})
        given = self.overrides("[default]", default)
        roles = {
            name: self.role(config, name, table)
            for name, table in self.tables("roles", data).items()
        }
        return Config(
            providers=providers,
            models=models,
            default=self.reference(config, "[default]", default.get("model")),
            defaults=replace(
                DEFAULTS,
                **{
                    name: value
                    for name, value in vars(given).items()
                    if value is not None
                },
            ),
            roles=roles,
            github=self.github(self.table("[github]", data.get("github", {}))),
            implement=self.implement(
                self.table("[implement]", data.get("implement", {}))
            ),
            paths=self.paths(self.table("[paths]", data.get("paths", {}))),
        )

    def provider(
        self, builtin: Provider | None, name: str, table: dict[str, object]
    ) -> Provider:
        """Read a provider; one of a built-in name keeps the fields it leaves out."""
        where = f"[providers.{name}]"
        if "api_key" in table:
            raise self.fail(
                f"{where} has `api_key`; keys never go in the file. Name the "
                "variable that holds it with `api_key_env`."
            )
        self.fields(where, table, _PROVIDER_FIELDS)
        table = {**(vars(builtin) if builtin else {}), **table}
        api = self.required(where, "api", table.get("api"))
        if api not in APIS:
            raise self.fail(f"{where} has unknown api {api!r}; use one of {APIS}.")
        base_url = self.string(where, "base_url", table.get("base_url"))
        if api == "openai-chat" and not base_url:
            raise self.fail(f"{where} uses openai-chat and needs a `base_url`.")
        api_key_env = self.string(where, "api_key_env", table.get("api_key_env"))
        if api_key_env and not api_key_env.endswith(_KEY_SUFFIXES):
            raise self.fail(
                f"{where} has api_key_env {api_key_env!r}, which must end in "
                "_KEY, _TOKEN, or _SECRET so the key is kept from the code of "
                "the repositories Wonka works on."
            )
        return Provider(
            name,
            api,
            base_url,
            api_key_env,
            builtin.efforts if builtin else None,
            builtin.max_output_tokens if builtin else None,
        )

    def model(
        self, providers: Mapping[str, Provider], name: str, table: dict[str, object]
    ) -> ModelChoice:
        where = f"[models.{name}]"
        if ":" in name:
            raise self.fail(f"{where}: a model's name may not contain ':'.")
        self.fields(where, table, _MODEL_FIELDS)
        provider = self.required(where, "provider", table.get("provider"))
        model = self.required(where, "model", table.get("model"))
        if provider not in providers:
            raise self.fail(f"{where} uses unknown provider {provider!r}.")
        return ModelChoice(
            providers[provider],
            model,
            self.overrides(where, table),
            self.efforts(where, table.get("efforts", {})),
        )

    def efforts(self, where: str, value: object) -> dict[str, str]:
        """Read a model's names for levels of EFFORTS."""
        efforts = self.table(f"{where} efforts", value)
        unknown = sorted(set(efforts) - set(EFFORTS))
        if unknown:
            raise self.fail(
                f"{where} efforts renames unknown level(s) {', '.join(unknown)}; "
                f"levels are {', '.join(EFFORTS)}."
            )
        return {
            level: self.required(f"{where} efforts", level, name)
            for level, name in efforts.items()
        }

    def role(self, config: Config, name: str, table: dict[str, object]) -> Role:
        where = f"[roles.{name}]"
        if name not in ROLES:
            raise self.fail(f"Unknown role {where}; roles are {', '.join(ROLES)}.")
        self.fields(where, table, _ROLE_FIELDS)
        if name in SINGLE_CALL_ROLES and "max_agent_steps" in table:
            raise self.fail(
                f"{where} makes a single model call and takes no max_agent_steps."
            )
        return Role(
            self.reference(config, where, table.get("model")),
            self.overrides(where, table),
        )

    def github(self, table: dict[str, object]) -> GitHubSettings:
        self.fields("[github]", table, _GITHUB_FIELDS)
        defaults = GitHubSettings()
        given = table.get("draft", defaults.draft)
        draft = next((mode for mode in get_args(DraftMode) if mode == given), None)
        if draft is None:
            raise self.fail(
                f"[github] has draft {given!r}; use one of "
                f"{', '.join(get_args(DraftMode))}."
            )
        given = table.get("branch_update", defaults.branch_update)
        update = next(
            (value for value in get_args(UpdateMethod) if value == given), None
        )
        if update is None:
            raise self.fail(
                f"[github] has branch_update {given!r}; use one of "
                f"{', '.join(get_args(UpdateMethod))}."
            )
        given = table.get("resolve_threads", defaults.resolve_threads)
        resolve = next(
            (value for value in get_args(ResolveThreads) if value == given), None
        )
        if resolve is None:
            raise self.fail(
                f"[github] has resolve_threads {given!r}; use one of "
                f"{', '.join(get_args(ResolveThreads))}."
            )
        squash = table.get("squash", defaults.squash)
        if not isinstance(squash, bool):
            raise self.fail("[github] needs `squash` as true or false.")
        associations = (
            self.strings("[github]", "trusted_associations", table)
            if "trusted_associations" in table
            else defaults.trusted_associations
        )
        if not associations or not set(associations) <= set(ASSOCIATIONS):
            raise self.fail(
                f"[github] has trusted_associations {list(associations)!r}; use "
                f"a non-empty list of {', '.join(ASSOCIATIONS)}."
            )
        app_id = self.positive("[github]", "app_id", table)
        key_file = self.local_path("[github]", "app_key_file", table)
        if (app_id is None) != (key_file is None):
            missing = "app_key_file" if key_file is None else "app_id"
            raise self.fail(
                f"[github] needs `{missing}` too: a GitHub App needs `app_id` "
                "and `app_key_file`."
            )
        domain = self.string(
            "[github]", "commit_email_domain", table.get("commit_email_domain")
        )
        if domain is not None and not _DOMAIN.fullmatch(domain):
            raise self.fail(
                f"[github] has commit_email_domain {domain!r}; use a domain such "
                "as acme.com."
            )
        if domain is not None and app_id is not None:
            raise self.fail(
                "[github] sets commit_email_domain with a GitHub App, whose "
                "commits use the App's own address; remove one of them."
            )
        return GitHubSettings(
            label=self.string("[github]", "label", table.get("label"))
            or defaults.label,
            branch_prefix=self.string(
                "[github]", "branch_prefix", table.get("branch_prefix")
            )
            or defaults.branch_prefix,
            base_branch=self.string(
                "[github]", "base_branch", table.get("base_branch")
            ),
            branch_update=update,
            draft=draft,
            squash=squash,
            max_open_pull_requests=self.positive(
                "[github]", "max_open_pull_requests", table
            ),
            skip_checks=self.strings("[github]", "skip_checks", table),
            trusted_associations=associations,
            trusted_logins=tuple(
                login.lower()
                for login in self.strings("[github]", "trusted_logins", table)
            ),
            max_bot_runs=self.positive("[github]", "max_bot_runs", table)
            or defaults.max_bot_runs,
            resolve_threads=resolve,
            app=AppCredentials(str(app_id), key_file) if app_id and key_file else None,
            commit_email_domain=domain,
        )

    def implement(self, table: dict[str, object]) -> ImplementSettings:
        self.fields("[implement]", table, _IMPLEMENT_FIELDS)
        defaults = ImplementSettings()
        return ImplementSettings(
            max_rounds=self.positive("[implement]", "max_rounds", table)
            or defaults.max_rounds,
            command_timeout_seconds=self.positive(
                "[implement]", "command_timeout_seconds", table
            )
            or defaults.command_timeout_seconds,
        )

    def paths(self, table: dict[str, object]) -> Paths:
        self.fields("[paths]", table, _PATH_FIELDS)
        defaults = Paths()
        return Paths(
            workspace=self.local_path("[paths]", "workspace", table)
            or defaults.workspace,
            prompts=self.local_path("[paths]", "prompts", table) or defaults.prompts,
        )

    def local_path(
        self, where: str, name: str, table: dict[str, object]
    ) -> Path | None:
        """Read a path; a relative one is relative to the config file's folder."""
        value = self.string(where, name, table.get(name))
        if value is None:
            return None
        return (self.path.parent / Path(value).expanduser()).resolve()

    def reference(
        self, config: Config, where: str, value: object
    ) -> ModelChoice | None:
        """Resolve a model the file names; it is never guessed."""
        reference = self.string(where, "model", value)
        if reference is None:
            return None
        found = config.find(reference)
        if found is None:
            raise self.fail(
                f"{where} names model {reference!r}, which is neither a named "
                "model nor <provider>:<model> with a known provider."
            )
        return found

    def overrides(self, where: str, table: dict[str, object]) -> Overrides:
        effort = table.get("reasoning_effort")
        if effort is not None and effort is not False and effort not in EFFORTS:
            raise self.fail(
                f"{where} has reasoning_effort {effort!r}; use one of "
                f"{', '.join(EFFORTS)}, or false to leave it out of requests."
            )
        return Overrides(
            reasoning_effort=effort,
            timeout_seconds=self.positive(where, "timeout_seconds", table),
            max_agent_steps=self.positive(where, "max_agent_steps", table),
            max_retries=self.count(where, "max_retries", table),
        )

    def tables(self, name: str, data: dict[str, object]) -> dict[str, dict]:
        tables = self.table(f"[{name}]", data.get(name, {}))
        return {
            key: self.table(f"[{name}.{key}]", value) for key, value in tables.items()
        }

    def table(self, where: str, value: object) -> dict[str, object]:
        if not isinstance(value, dict):
            raise self.fail(f"{where} must be a table.")
        return value

    def fields(self, where: str, table: dict[str, object], allowed: set[str]) -> None:
        unknown = sorted(set(table) - allowed)
        if unknown:
            raise self.fail(f"{where} has unknown field(s): {', '.join(unknown)}.")

    def string(self, where: str, name: str, value: object) -> str | None:
        return None if value is None else self.required(where, name, value)

    def strings(
        self, where: str, name: str, table: dict[str, object]
    ) -> tuple[str, ...]:
        values = table.get(name, [])
        if not isinstance(values, list):
            raise self.fail(f"{where} needs `{name}` as a list of strings.")
        return tuple(self.required(where, name, value) for value in values)

    def required(self, where: str, name: str, value: object) -> str:
        if not isinstance(value, str) or not value:
            raise self.fail(f"{where} needs `{name}` as a non-empty string.")
        return value

    def count(self, where: str, name: str, table: dict[str, object]) -> int | None:
        value = table.get(name)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise self.fail(f"{where} needs `{name}` as a whole number, 0 or more.")
        return value

    def positive(self, where: str, name: str, table: dict[str, object]) -> int | None:
        value = table.get(name)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise self.fail(f"{where} needs `{name}` as a positive integer.")
        return value

"""The config file: providers, named models, the default model, and roles."""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from wonka.models import APIS, Provider, builtin_providers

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
_SINGLE_CALL_ROLES = ("triage", "pull_request", "commit", "reply", "lessons")
# Endings that keep a variable out of the environment of a clone's code.
_KEY_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET")
_PROVIDER_FIELDS = {"api", "base_url", "api_key_env"}
_SETTING_FIELDS = {"reasoning_effort", "timeout_seconds", "max_agent_steps"}
_MODEL_FIELDS = {"provider", "model", *_SETTING_FIELDS}
_ROLE_FIELDS = {"model", *_SETTING_FIELDS}


class ConfigError(ValueError):
    """The config file cannot be used."""


@dataclass(frozen=True)
class Overrides:
    """Settings that replace the `WONKA_*` defaults; None means not set.

    A `reasoning_effort` of False leaves the field out of requests.
    """

    reasoning_effort: str | Literal[False] | None = None
    timeout_seconds: int | None = None
    max_agent_steps: int | None = None


@dataclass(frozen=True)
class ModelChoice:
    """A model on a provider, with the settings the config gives it."""

    provider: Provider
    model: str
    overrides: Overrides = Overrides()


@dataclass(frozen=True)
class Role:
    """What the config says about one agent role."""

    model: ModelChoice | None = None
    overrides: Overrides = Overrides()


@dataclass(frozen=True)
class Config:
    providers: Mapping[str, Provider] = field(default_factory=builtin_providers)
    models: Mapping[str, ModelChoice] = field(default_factory=dict)
    default: ModelChoice | None = None
    roles: Mapping[str, Role] = field(default_factory=dict)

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
        `kimi-` or `moonshot-` to Moonshot AI, and everything else to OpenAI.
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
        self.fields("the file", data, {"providers", "models", "default", "roles"})
        providers = builtin_providers()
        for name, table in self.tables("providers", data).items():
            providers[name] = self.provider(name, table)
        models = {
            name: self.model(providers, name, table)
            for name, table in self.tables("models", data).items()
        }
        config = Config(providers=providers, models=models)
        default = self.table("[default]", data.get("default", {}))
        self.fields("[default]", default, {"model"})
        roles = {
            name: self.role(config, name, table)
            for name, table in self.tables("roles", data).items()
        }
        return Config(
            providers=providers,
            models=models,
            default=self.reference(config, "[default]", default.get("model")),
            roles=roles,
        )

    def provider(self, name: str, table: dict[str, object]) -> Provider:
        where = f"[providers.{name}]"
        if "api_key" in table:
            raise self.fail(
                f"{where} has `api_key`; keys never go in the file. Name the "
                "variable that holds it with `api_key_env`."
            )
        self.fields(where, table, _PROVIDER_FIELDS)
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
        return Provider(name, api, base_url, api_key_env)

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
        return ModelChoice(providers[provider], model, self.overrides(where, table))

    def role(self, config: Config, name: str, table: dict[str, object]) -> Role:
        where = f"[roles.{name}]"
        if name not in ROLES:
            raise self.fail(f"Unknown role {where}; roles are {', '.join(ROLES)}.")
        self.fields(where, table, _ROLE_FIELDS)
        if name in _SINGLE_CALL_ROLES and "max_agent_steps" in table:
            raise self.fail(
                f"{where} makes a single model call and takes no max_agent_steps."
            )
        return Role(
            self.reference(config, where, table.get("model")),
            self.overrides(where, table),
        )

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
        if effort is not None and effort is not False:
            effort = self.string(where, "reasoning_effort", effort)
        return Overrides(
            reasoning_effort=effort,
            timeout_seconds=self.positive(where, "timeout_seconds", table),
            max_agent_steps=self.positive(where, "max_agent_steps", table),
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

    def required(self, where: str, name: str, value: object) -> str:
        if not isinstance(value, str) or not value:
            raise self.fail(f"{where} needs `{name}` as a non-empty string.")
        return value

    def positive(self, where: str, name: str, table: dict[str, object]) -> int | None:
        value = table.get(name)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise self.fail(f"{where} needs `{name}` as a positive integer.")
        return value

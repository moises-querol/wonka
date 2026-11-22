"""The config file and its profiles folder.

The file holds providers, roles, and the settings of the commands; each
`*.toml` in the `profiles` folder beside it holds profiles, one table each.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Final, Literal, TypeVar, cast, get_args

from wonka.git import ASSOCIATIONS, GITHUB_COM, GitHubHost, UpdateMethod, is_slug
from wonka.models import APIS, EFFORTS, Provider, builtin_providers

ROLES = (
    "plan",
    "implement",
    "review",
    "refactor",
    "rebase",
    "triage",
    "amend",
    "pull_request",
    "commit",
    "reply",
    "lessons",
)
# Roles that make one model call, so a step limit means nothing to them.
SINGLE_CALL_ROLES = ("triage", "amend", "pull_request", "commit", "reply", "lessons")
# Endings that keep a variable out of the environment of a clone's code.
_KEY_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET")
_SECTIONS = {
    "providers",
    "roles",
    "max_agent_steps",
    "github",
    "apply",
    "budget",
    "paths",
    "serve",
    "repositories",
    "toolchains",
}
_PROVIDER_FIELDS = {"api", "base_url", "api_key_env"}
_PROFILE_FIELDS = {
    "provider",
    "model",
    "reasoning_effort",
    "timeout_seconds",
    "max_retries",
    "max_output_tokens",
    "efforts",
}
# The step limit of a role that neither [max_agent_steps] nor its default sets.
DEFAULT_STEPS = 20
# Each agent's built-in limit, set to cover what its runs usually take.
BUILTIN_STEPS = {
    "plan": 40,
    "implement": 120,
    "review": 40,
    "refactor": 60,
    "rebase": 40,
}
_GITHUB_FIELDS = {
    "url",
    "org",
    "repositories",
    "code_repositories",
    "label",
    "status_label_prefix",
    "branch_prefix",
    "base_branch",
    "branch_update",
    "draft",
    "squash",
    "auto_merge",
    "read_check",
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
_OWNER = re.compile(r"[\w.-]+")
_DOMAIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9-]+)*")
_SERVE_FIELDS = {"address", "workers", "shutdown_seconds"}
_ADDRESS = re.compile(r"(?P<host>[^\s:]+|\[[0-9A-Fa-f:]+\]):(?P<port>\d{1,5})")
_APPLY_FIELDS = {
    "max_rounds",
    "command_timeout_seconds",
    "agent_timeout_seconds",
    "max_opened_issues",
}
_BUDGET_FIELDS = {"max_tokens_per_repository_per_day"}
_PATH_FIELDS = {"workspace", "prompts"}
# The detected toolchains, each with an image `[toolchains.<name>]` may set.
TOOLCHAINS = ("python", "go", "node")
_TOOLCHAIN_FIELDS = {"image"}
_REPOSITORY_FIELDS = {"image", "install", "test", "lint", "folders"}
DraftMode = Literal["until-green", "always", "never"]
# The largest measured size of pull request Wonka squash-merges, `never`, or
# `yolo` for any size.
AutoMerge = Literal["never", "S", "M", "yolo"]
# The `auto_merge` value that merges a pull request of any size.
YOLO: Final = "yolo"
ResolveThreads = Literal["bots", "always", "never"]
_CHOICES = {
    "draft": DraftMode,
    "branch_update": UpdateMethod,
    "resolve_threads": ResolveThreads,
    "auto_merge": AutoMerge,
}
_Choice = TypeVar("_Choice", bound=str)


class ConfigError(ValueError):
    """The config file cannot be used."""


@dataclass(frozen=True)
class Profile:
    """A model on a provider and its tuning, under the name the config gives it.

    A `reasoning_effort` of False leaves the field out of requests. `efforts`
    are the model's own names for levels of EFFORTS, over its provider's.
    `max_output_tokens` caps one answer; None leaves the provider's cap.
    """

    name: str
    provider: Provider
    model: str
    reasoning_effort: str | Literal[False] = "medium"
    timeout_seconds: int = 120
    max_retries: int = 3
    efforts: Mapping[str, str] = field(default_factory=dict)
    max_output_tokens: int | None = None

    def effort(self) -> str | None:
        """Return what this model is sent for its effort, or None for nothing."""
        level = self.reasoning_effort
        if level is False:
            return None
        return self.efforts.get(level) or self.provider.effort(level)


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
    `auto_merge` is the largest size, `S` or `M`, that a ready pull request's
    change may measure for Wonka to squash-merge it once every check passed;
    `yolo` merges any size and `never` merges none.
    `read_check` keeps a pull request Wonka manages a draft, and unmerged,
    until a trusted person replies with the word hidden in its review comments.
    `max_open_pull_requests` caps Wonka's open pull requests in a repository:
    at the cap, `work` starts no other issue.
    `skip_checks` names CI checks Wonka ignores, each may use `*` wildcards.
    Comments are read from authors whose association is in
    `trusted_associations` or whose login is in `trusted_logins`, in lower
    case. After `max_bot_runs` runs in a row started only by bots' comments,
    bots' comments on the pull request are ignored.
    `resolve_threads` says whose threads Wonka resolves once it changed code
    for them: `bots`, `always`, or `never`.
    Without `app`, Wonka acts as the owner of the `gh` token, and its commits
    use an address at `commit_email_domain` when one is set.
    `host` is the GitHub server of `url`. Without a repository, `wonka work`
    takes the issues of `repositories`, or else of every repository of `org`.
    `code_repositories` are the repositories issues may change instead of
    their own; empty, each issue changes the repository it is in.
    `status_label_prefix` starts the labels that show an issue waiting for a
    person; empty, Wonka puts none on.
    """

    host: GitHubHost = GITHUB_COM
    org: str | None = None
    repositories: tuple[str, ...] = ()
    code_repositories: tuple[str, ...] = ()
    label: str = "wonka"
    status_label_prefix: str = "wk-"
    branch_prefix: str = "wonka/"
    base_branch: str | None = None
    branch_update: UpdateMethod = "rebase"
    draft: DraftMode = "until-green"
    squash: bool = True
    auto_merge: AutoMerge = "never"
    read_check: bool = False
    max_open_pull_requests: int = 5
    skip_checks: tuple[str, ...] = (".github/dependabot.yml",)
    trusted_associations: tuple[str, ...] = ASSOCIATIONS
    trusted_logins: tuple[str, ...] = ()
    max_bot_runs: int = 3
    resolve_threads: ResolveThreads = "bots"
    app: AppCredentials | None = None
    commit_email_domain: str | None = None


@dataclass(frozen=True)
class ServeSettings:
    """Where `wonka serve` listens, how many issues it works on at once, and
    how long running steps get to finish once it is asked to stop."""

    host: str = "127.0.0.1"
    port: int = 8080
    workers: int = 2
    shutdown_seconds: int = 60


@dataclass(frozen=True)
class ApplySettings:
    max_rounds: int = 5
    command_timeout_seconds: int = 300
    agent_timeout_seconds: int = 3600
    max_opened_issues: int = 3


@dataclass(frozen=True)
class RepositorySettings:
    """What one repository's root toolchain overrides; None keeps the detected value.

    `lint` None keeps the detected lint commands, while an empty list removes
    them. `folders` lists the folders, other than the root, that may hold a
    toolchain; None looks in every top-level folder.
    """

    image: str | None = None
    install: str | None = None
    test: str | None = None
    lint: tuple[str, ...] | None = None
    folders: tuple[str, ...] | None = None


def _home_path(name: str) -> Path:
    return Path("~/.wonka", name).expanduser().resolve()


@dataclass(frozen=True)
class BudgetSettings:
    """The token limit of one repository in a UTC day.

    It counts every billed token, cache reads included, and is off when None.
    """

    max_tokens_per_repository_per_day: int | None = None


@dataclass(frozen=True)
class Paths:
    """The folder of one sub-folder per issue, and of prompts that replace ours."""

    workspace: Path = field(default_factory=lambda: _home_path("workspace"))
    prompts: Path = field(default_factory=lambda: _home_path("prompts"))


@dataclass(frozen=True)
class Config:
    """The parsed config file.

    `roles` maps a role, or `default` for the roles not listed, to the
    profile it runs; `max_agent_steps` maps a role, or `default`, to the step
    limit the file sets for it.
    """

    providers: Mapping[str, Provider] = field(default_factory=builtin_providers)
    profiles: Mapping[str, Profile] = field(default_factory=dict)
    roles: Mapping[str, Profile] = field(default_factory=dict)
    max_agent_steps: Mapping[str, int] = field(default_factory=dict)
    github: GitHubSettings = GitHubSettings()
    apply: ApplySettings = ApplySettings()
    budget: BudgetSettings = BudgetSettings()
    paths: Paths = field(default_factory=Paths)
    serve: ServeSettings = ServeSettings()
    repositories: Mapping[str, RepositorySettings] = field(default_factory=dict)
    toolchain_images: Mapping[str, str] = field(default_factory=dict)

    def find(self, reference: str) -> Profile | None:
        """Look up a profile, or `<provider>:<model>` with a known provider.

        `<provider>:<model>` runs with the built-in tuning.
        """
        if reference in self.profiles:
            return self.profiles[reference]
        prefix, separator, model = reference.partition(":")
        provider = self.providers.get(prefix)
        if separator and model and provider:
            return Profile(f"{provider.name}:{model}", provider, model)
        return None

    def choose(self, reference: str) -> Profile:
        """Resolve a model name from the environment, guessing its provider last.

        Names starting with `claude` go to Anthropic, `gemini-` to Google
        Gemini, `mimo-` to Xiaomi MiMo, `kimi-` or `moonshot-` to Moonshot AI,
        `deepseek-` to DeepSeek, `qwen` to Qwen Cloud, `glm-` to Z.ai, and
        everything else to OpenAI.
        """
        found = self.find(reference)
        if found:
            return found
        lowered = reference.lower()
        if lowered.startswith("claude"):
            provider = "anthropic"
        elif lowered.startswith("gemini-"):
            provider = "gemini"
        elif lowered.startswith("mimo-"):
            provider = "mimo"
        elif lowered.startswith(("kimi-", "moonshot-")):
            provider = "moonshot"
        elif lowered.startswith("deepseek-"):
            provider = "deepseek"
        elif lowered.startswith("qwen"):
            provider = "qwen"
        elif lowered.startswith("glm-"):
            provider = "zai"
        else:
            provider = "openai"
        chosen = self.providers[provider]
        return Profile(f"{chosen.name}:{reference}", chosen, reference)

    def steps(self, role: str) -> int:
        """Return a role's step limit: its own, the default, else the built-in."""
        limits = self.max_agent_steps
        return (
            limits.get(role)
            or limits.get("default")
            or BUILTIN_STEPS.get(role, DEFAULT_STEPS)
        )


def load_config(path: Path, required: bool) -> Config:
    """Read the config file and the profiles folder beside it.

    A missing file is an error only when `required` is set; without it, the
    built-in settings hold, with the folder's profiles.
    """
    try:
        data = _read_toml(path)
    except FileNotFoundError:
        if required:
            raise ConfigError(f"Config file {path} does not exist.") from None
        data = {}
    parser = _Parser(path)
    parser.fields("the file", data, _SECTIONS)
    providers = builtin_providers()
    for name, table in parser.tables("providers", data).items():
        providers[name] = parser.provider(providers.get(name), name, table)
    profiles = _profiles(path.parent / "profiles", providers)
    return parser.parse(data, Config(providers=providers, profiles=profiles))


def _profiles(folder: Path, providers: Mapping[str, Provider]) -> dict[str, Profile]:
    """Read every profile of the folder; a name may be defined only once."""
    profiles: dict[str, Profile] = {}
    found_in: dict[str, Path] = {}
    files = sorted(folder.glob("*.toml")) if folder.is_dir() else []
    for file in files:
        parser = _Parser(file)
        for name, value in _read_toml(file).items():
            if name in found_in:
                raise parser.fail(f"[{name}] is defined in {found_in[name]} too.")
            profiles[name] = parser.profile(
                providers, name, parser.table(f"[{name}]", value)
            )
            found_in[name] = file
    return profiles


def _read_toml(path: Path) -> dict[str, object]:
    text = path.read_text(encoding="utf-8")
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: invalid TOML: {error}") from error


@dataclass
class _Parser:
    path: Path

    def fail(self, problem: str) -> ConfigError:
        return ConfigError(f"{self.path}: {problem}")

    def parse(self, data: dict[str, object], config: Config) -> Config:
        """Read the rest of the file, given its providers and the profiles."""
        return replace(
            config,
            roles=self.roles(config, self.section("roles", data)),
            max_agent_steps=self.steps(self.section("max_agent_steps", data)),
            github=self.github(self.section("github", data)),
            apply=self.apply(self.section("apply", data)),
            budget=self.budget(self.section("budget", data)),
            paths=self.paths(self.section("paths", data)),
            serve=self.serve(self.section("serve", data)),
            repositories=self.repositories(data),
            toolchain_images=self.toolchain_images(data),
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
        base_url = self.string(where, "base_url", table)
        if api == "openai-chat" and not base_url:
            raise self.fail(f"{where} uses openai-chat and needs a `base_url`.")
        api_key_env = self.string(where, "api_key_env", table)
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

    def profile(
        self, providers: Mapping[str, Provider], name: str, table: dict[str, object]
    ) -> Profile:
        where = f"[{name}]"
        if ":" in name:
            raise self.fail(f"{where}: a profile's name may not contain ':'.")
        self.fields(where, table, _PROFILE_FIELDS)
        provider = self.required(where, "provider", table.get("provider"))
        model = self.required(where, "model", table.get("model"))
        if provider not in providers:
            raise self.fail(f"{where} uses unknown provider {provider!r}.")
        effort = table.get("reasoning_effort", "medium")
        if effort is not False and effort not in EFFORTS:
            raise self.fail(
                f"{where} has reasoning_effort {effort!r}; use one of "
                f"{', '.join(EFFORTS)}, or false to leave it out of requests."
            )
        defaults = Profile(name, providers[provider], model)
        retries = self.count(where, "max_retries", table)
        return Profile(
            name,
            providers[provider],
            model,
            effort,
            self.positive(where, "timeout_seconds", table) or defaults.timeout_seconds,
            defaults.max_retries if retries is None else retries,
            self.efforts(where, table.get("efforts", {})),
            self.positive(where, "max_output_tokens", table),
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

    def roles(self, config: Config, table: dict[str, object]) -> dict[str, Profile]:
        """Read which profile runs each role, and the default of the others."""
        self.known_roles("[roles]", table)
        roles: dict[str, Profile] = {}
        for role, value in table.items():
            reference = self.required("[roles]", role, value)
            found = config.find(reference)
            if found is None:
                raise self.fail(
                    f"[roles] {role} names {reference!r}, which is neither a "
                    "profile nor <provider>:<model> with a known provider."
                )
            roles[role] = found
        return roles

    def steps(self, table: dict[str, object]) -> dict[str, int]:
        """Read each role's step limit, and the default of the others."""
        self.known_roles("[max_agent_steps]", table)
        single = sorted(set(table) & set(SINGLE_CALL_ROLES))
        if single:
            raise self.fail(
                f"[max_agent_steps] sets {', '.join(single)}, which make(s) a "
                "single model call and take(s) no step limit."
            )
        limits: dict[str, int] = {}
        for role in table:
            limits[role] = self.positive("[max_agent_steps]", role, table) or 0
        return limits

    def known_roles(self, where: str, table: dict[str, object]) -> None:
        keys = ("default", *ROLES)
        unknown = sorted(set(table) - set(keys))
        if unknown:
            raise self.fail(
                f"{where} has unknown role(s) {', '.join(unknown)}; roles are "
                f"{', '.join(keys)}."
            )

    def github(self, table: dict[str, object]) -> GitHubSettings:
        self.fields("[github]", table, _GITHUB_FIELDS)
        defaults = GitHubSettings()
        draft: DraftMode = self.choice("draft", table, defaults.draft)
        update: UpdateMethod = self.choice(
            "branch_update", table, defaults.branch_update
        )
        resolve: ResolveThreads = self.choice(
            "resolve_threads", table, defaults.resolve_threads
        )
        squash = self.boolean("squash", table, defaults.squash)
        auto_merge: AutoMerge = self.choice("auto_merge", table, defaults.auto_merge)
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
        domain = self.string("[github]", "commit_email_domain", table)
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
        url = self.string("[github]", "url", table)
        try:
            host = GitHubHost(url) if url is not None else defaults.host
        except ValueError as error:
            raise self.fail(f"[github] has url {url!r}; {error}") from None
        org = self.string("[github]", "org", table)
        if org is not None and not _OWNER.fullmatch(org):
            raise self.fail(
                f"[github] has org {org!r}; use the name of an organisation or user."
            )
        repositories = self.slugs("repositories", table)
        label = self.string("[github]", "label", table) or defaults.label
        status_prefix = table.get("status_label_prefix", defaults.status_label_prefix)
        if not isinstance(status_prefix, str):
            raise self.fail("[github] needs `status_label_prefix` as a string.")
        if status_prefix.startswith(f"{label}:"):
            raise self.fail(
                f"[github] has status_label_prefix {status_prefix!r}, which "
                f"would read as a `{label}:<owner>/<repository>` label."
            )
        return GitHubSettings(
            host=host,
            org=org,
            repositories=repositories,
            code_repositories=self.slugs("code_repositories", table),
            label=label,
            status_label_prefix=status_prefix,
            branch_prefix=self.string("[github]", "branch_prefix", table)
            or defaults.branch_prefix,
            base_branch=self.string("[github]", "base_branch", table),
            branch_update=update,
            draft=draft,
            squash=squash,
            auto_merge=auto_merge,
            read_check=self.boolean("read_check", table, defaults.read_check),
            max_open_pull_requests=self.positive(
                "[github]", "max_open_pull_requests", table
            )
            or defaults.max_open_pull_requests,
            skip_checks=self.strings("[github]", "skip_checks", table)
            if "skip_checks" in table
            else defaults.skip_checks,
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

    def slugs(self, name: str, table: dict[str, object]) -> tuple[str, ...]:
        """Read a `[github]` list of repositories, each `<owner>/<repository>`."""
        entries = self.strings("[github]", name, table)
        for entry in entries:
            if not is_slug(entry):
                raise self.fail(
                    f"[github] {name} has {entry!r}; use <owner>/<repository>."
                )
        return entries

    def choice(self, name: str, table: dict[str, object], default: _Choice) -> _Choice:
        """Read a `[github]` field that takes one of the values of its Literal."""
        options = get_args(_CHOICES[name])
        given = table.get(name, default)
        if given not in options:
            raise self.fail(
                f"[github] has {name} {given!r}; use one of {', '.join(options)}."
            )
        return cast(_Choice, given)

    def boolean(self, name: str, table: dict[str, object], default: bool) -> bool:
        value = table.get(name, default)
        if not isinstance(value, bool):
            raise self.fail(f"[github] needs `{name}` as true or false.")
        return value

    def apply(self, table: dict[str, object]) -> ApplySettings:
        self.fields("[apply]", table, _APPLY_FIELDS)
        defaults = ApplySettings()
        return ApplySettings(
            max_rounds=self.positive("[apply]", "max_rounds", table)
            or defaults.max_rounds,
            command_timeout_seconds=self.positive(
                "[apply]", "command_timeout_seconds", table
            )
            or defaults.command_timeout_seconds,
            agent_timeout_seconds=self.positive(
                "[apply]", "agent_timeout_seconds", table
            )
            or defaults.agent_timeout_seconds,
            max_opened_issues=self.positive("[apply]", "max_opened_issues", table)
            or defaults.max_opened_issues,
        )

    def budget(self, table: dict[str, object]) -> BudgetSettings:
        """Read the daily token limit, off when it is left out."""
        self.fields("[budget]", table, _BUDGET_FIELDS)
        return BudgetSettings(
            max_tokens_per_repository_per_day=self.positive(
                "[budget]", "max_tokens_per_repository_per_day", table
            ),
        )

    def serve(self, table: dict[str, object]) -> ServeSettings:
        self.fields("[serve]", table, _SERVE_FIELDS)
        defaults = ServeSettings()
        workers = self.positive("[serve]", "workers", table) or defaults.workers
        shutdown = (
            self.positive("[serve]", "shutdown_seconds", table)
            or defaults.shutdown_seconds
        )
        address = self.string("[serve]", "address", table)
        if address is None:
            return ServeSettings(workers=workers, shutdown_seconds=shutdown)
        match = _ADDRESS.fullmatch(address)
        if not match or not 0 < int(match["port"]) < 65536:
            raise self.fail(
                f"[serve] has address {address!r}; use <host>:<port>, such as "
                "127.0.0.1:8080."
            )
        return ServeSettings(
            match["host"].strip("[]"), int(match["port"]), workers, shutdown
        )

    def paths(self, table: dict[str, object]) -> Paths:
        self.fields("[paths]", table, _PATH_FIELDS)
        defaults = Paths()
        return Paths(
            workspace=self.local_path("[paths]", "workspace", table)
            or defaults.workspace,
            prompts=self.local_path("[paths]", "prompts", table) or defaults.prompts,
        )

    def repositories(self, data: dict[str, object]) -> dict[str, RepositorySettings]:
        """Read each repository's toolchain overrides, keyed by its slug."""
        return {
            slug: self.repository(slug, table)
            for slug, table in self.tables("repositories", data).items()
        }

    def toolchain_images(self, data: dict[str, object]) -> dict[str, str]:
        """Read the image each toolchain runs in instead of its built-in one."""
        images: dict[str, str] = {}
        for name, table in self.tables("toolchains", data).items():
            where = f"[toolchains.{name}]"
            if name not in TOOLCHAINS:
                raise self.fail(f"{where}: use one of {', '.join(TOOLCHAINS)}.")
            self.fields(where, table, _TOOLCHAIN_FIELDS)
            image = self.string(where, "image", table)
            if image is not None:
                images[name] = image
        return images

    def repository(self, slug: str, table: dict[str, object]) -> RepositorySettings:
        where = f'[repositories."{slug}"]'
        if not is_slug(slug):
            raise self.fail(f"{where}: use <owner>/<repository> as the key.")
        self.fields(where, table, _REPOSITORY_FIELDS)
        return RepositorySettings(
            image=self.string(where, "image", table),
            install=self.string(where, "install", table),
            test=self.string(where, "test", table),
            lint=self.strings(where, "lint", table) if "lint" in table else None,
            folders=self.folders(where, table) if "folders" in table else None,
        )

    def folders(self, where: str, table: dict[str, object]) -> tuple[str, ...]:
        """Read folders inside the repository, written relative to its root."""
        folders = []
        for value in self.strings(where, "folders", table):
            folder = PurePosixPath(value)
            if folder.is_absolute() or ".." in folder.parts or not folder.parts:
                raise self.fail(
                    f"{where}: `folders` takes paths inside the repository, "
                    f'relative to its root, such as "web", not {value!r}.'
                )
            folders.append(str(folder))
        return tuple(folders)

    def local_path(
        self, where: str, name: str, table: dict[str, object]
    ) -> Path | None:
        """Read a path; a relative one is relative to the config file's folder."""
        value = self.string(where, name, table)
        if value is None:
            return None
        return (self.path.parent / Path(value).expanduser()).resolve()

    def section(self, name: str, data: dict[str, object]) -> dict[str, object]:
        return self.table(f"[{name}]", data.get(name, {}))

    def tables(self, name: str, data: dict[str, object]) -> dict[str, dict]:
        tables = self.section(name, data)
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

    def string(self, where: str, name: str, table: dict[str, object]) -> str | None:
        value = table.get(name)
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

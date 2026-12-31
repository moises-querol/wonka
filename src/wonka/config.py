"""The settings Wonka runs with, as the config file gives them.

`wonka.config_file` reads them from the file and its profiles folder.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal, get_args
from urllib.parse import urlsplit

from wonka.git import ASSOCIATIONS, GITHUB_COM, GitHubHost, UpdateMethod
from wonka.providers import Provider, builtin_providers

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
DraftMode = Literal["until-green", "always", "never"]
DRAFT_MODES: tuple[str, ...] = get_args(DraftMode)
# The largest measured size of pull request Wonka squash-merges, `never`, or
# `yolo` for any size.
AutoMerge = Literal["never", "S", "M", "yolo"]
# The `auto_merge` value that merges a pull request of any size.
YOLO: Final = "yolo"
# The `auto_merge` values from the one that merges least to the one that merges most.
AUTO_MERGE_ORDER: tuple[AutoMerge, ...] = ("never", "S", "M", YOLO)
ResolveThreads = Literal["bots", "always", "never"]
# Whether new packages that pass every check need no person, each list waits for
# a person, or Wonka adds none.
NewPackages = Literal["auto", "ask", "never"]
Severity = Literal["low", "moderate", "high", "critical"]
# From the least severe to the most.
SEVERITIES: tuple[Severity, ...] = get_args(Severity)
# Where a setting a step used came from: Wonka's default, the operator's
# config file, or the target repository's `.wonka.yaml`.
SettingSource = Literal["default", "config", "repository"]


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
    `given` names the fields the config file sets, so a setting's source can
    be told from its default.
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
    max_open_pull_requests: int = 5
    skip_checks: tuple[str, ...] = (".github/dependabot.yml",)
    trusted_associations: tuple[str, ...] = ASSOCIATIONS
    trusted_logins: tuple[str, ...] = ()
    max_bot_runs: int = 3
    resolve_threads: ResolveThreads = "bots"
    app: AppCredentials | None = None
    commit_email_domain: str | None = None
    given: frozenset[str] = field(default=frozenset(), compare=False)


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
    work_filed_bugs: bool = False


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


@dataclass(frozen=True)
class ToolchainImage:
    """The image a toolchain runs in, as `[toolchains.<name>]` names it.

    `{version}` in `image` stands for the version a folder declares, or else
    `default_version`; None means there is no version to fall back on.
    `configured` says the config file sets the image, rather than the shipped
    defaults.
    """

    image: str
    default_version: str | None = None
    configured: bool = field(default=False, compare=False)


@dataclass(frozen=True)
class RepositoryFile:
    """What a target repository's `.wonka.yaml` sets, once validated.

    `name` is the file it came from and `blob` the git hash of its content.
    None, or a role or toolchain left out, keeps the operator's setting.
    `roles` maps a role to the name of one of the operator's profiles, and
    `images` a toolchain to its image, which may hold `{version}`.
    """

    name: str
    blob: str
    draft: DraftMode | None = None
    squash: bool | None = None
    branch_update: UpdateMethod | None = None
    base_branch: str | None = None
    resolve_threads: ResolveThreads | None = None
    auto_merge: AutoMerge | None = None
    skip_checks: tuple[str, ...] | None = None
    roles: Mapping[str, str] = field(default_factory=dict)
    images: Mapping[str, str] = field(default_factory=dict)


def _home_path(name: str) -> Path:
    return Path("~/.wonka", name).expanduser().resolve()


@dataclass(frozen=True)
class BudgetSettings:
    """The token limit of one repository in a UTC day.

    It counts every billed token, cache reads included, and is off when None.
    """

    max_tokens_per_repository_per_day: int | None = None


@dataclass(frozen=True)
class RetentionSettings:
    """How long Wonka keeps what a finished issue leaves, as `[retention]` sets.

    `clone_days` counts from when the issue finished and `record_days` from
    its log's last update; 0 deletes at once, when the step that finishes the
    issue ends. `lessons` False learns no lessons and forgets the kept ones.
    The values here equal the shipped ones in `defaults.toml`.
    """

    clone_days: int = 0
    record_days: int = 30
    lessons: bool = True


@dataclass(frozen=True)
class DependencySettings:
    """The checks on packages new to a repository, as `[dependencies]` sets.

    With `new_packages` as "auto", packages that all pass every check need no
    person. A package released less than `min_age_days` ago fails, and so does
    one with a vulnerability of `refuse_severity` or above. With 0 days only a
    missing or future release date does.
    """

    new_packages: NewPackages = "auto"
    min_age_days: int = 7
    refuse_severity: Severity = "high"


# The schemes `[sandbox] install_proxy` may name; a proxy speaks HTTP.
PROXY_SCHEMES = ("http", "https")


def proxy_host_and_port(proxy: str) -> tuple[str, int] | None:
    """Return the host and port a proxy URL names, or None when it names none.

    The URL must carry an `http` or `https` scheme, a host, and a port.
    """
    parsed = urlsplit(proxy)
    try:
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme not in PROXY_SCHEMES or not parsed.hostname or port is None:
        return None
    return parsed.hostname, port


@dataclass(frozen=True)
class SandboxSettings:
    """The OCI runtime podman runs containers with, its own default when None.

    `install_proxy` is the operator's proxy, an `http://` or `https://` URL
    with a port, that the install's downloads go through. Set, the install
    container reaches that proxy alone, and an install stops instead of
    running with a wider network when pasta cannot keep it to the proxy.
    """

    runtime: str | None = None
    install_proxy: str | None = None


@dataclass(frozen=True)
class Paths:
    """The folder of one sub-folder per issue, of prompts that replace ours,
    and the database file: `wonka.db` at the workspace's root when None."""

    workspace: Path = field(default_factory=lambda: _home_path("workspace"))
    prompts: Path = field(default_factory=lambda: _home_path("prompts"))
    database: Path | None = None


@dataclass(frozen=True)
class Config:
    """The parsed config file.

    `roles` maps a role, or `default` for the roles not listed, to the
    profile it runs; `max_agent_steps` maps a role, or `default`, to the step
    limit the file sets for it. `toolchains` holds each toolchain's image, the
    shipped defaults with the keys the file sets. `allowed_images` are the
    patterns, with `*` wildcards, an image a repository's `.wonka.yaml` names
    must match; empty, the file may name none.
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
    retention: RetentionSettings = RetentionSettings()
    sandbox: SandboxSettings = SandboxSettings()
    dependencies: DependencySettings = DependencySettings()
    repositories: Mapping[str, RepositorySettings] = field(default_factory=dict)
    toolchains: Mapping[str, ToolchainImage] = field(default_factory=dict)
    allowed_images: tuple[str, ...] = ()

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

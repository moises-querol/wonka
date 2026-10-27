"""Read-only diagnostics for local setup, models, and one repository."""

from __future__ import annotations

import argparse
import logging
import os
import re
import tempfile
import tomllib
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from importlib.resources import files

from langchain_core.exceptions import (
    ModelAuthenticationError,
    ModelNotFoundError,
    ModelPermissionDeniedError,
    ModelTimeoutError,
)
from langchain_core.tools import tool

from wonka import settings
from wonka.config import ROLES, SINGLE_CALL_ROLES, Config
from wonka.git import (
    GITHUB_COM,
    Account,
    AppError,
    GitError,
    GitHub,
    GitHubApp,
    GitHubHost,
    IssueReference,
    RepositoryReference,
    default_branch,
    process,
    remote_has_branch,
)
from wonka.models import ModelFactory, ModelSettings, builtin_providers
from wonka.prompts import SECURITY

logger = logging.getLogger(__name__)
# Retired variables that held a number, whose malformed values are named apart.
_LIMIT_VARIABLES = {
    "WONKA_MAX_ROUNDS",
    "WONKA_MAX_AGENT_STEPS",
    "WONKA_MODEL_TIMEOUT_SECONDS",
    "WONKA_COMMAND_TIMEOUT_SECONDS",
}


class State(Enum):
    PASS = "PASS"  # noqa: S105 - checklist status, not a credential
    FAIL = "FAIL"
    NOT_VERIFIED = "NOT VERIFIED"


@dataclass(frozen=True)
class Result:
    state: State
    name: str
    detail: str


class Checklist:
    """Collect every result instead of stopping at the first failed check."""

    def __init__(self) -> None:
        self.results: list[Result] = []
        self.secrets: list[str] = []

    def add(self, state: State, name: str, detail: str) -> None:
        result = Result(state, name, self.redact(detail))
        self.results.append(result)
        print(f"[{result.state.value}] {result.name}: {result.detail}")
        logger.debug("%s: %s", result.name, result.detail)

    def redact(self, text: str) -> str:
        """Remove known credentials from local and remote error messages."""
        for value in sorted(
            {value for value in self.secrets if value}, key=len, reverse=True
        ):
            text = text.replace(value, "<redacted>")
        return text

    def run(self, name: str, check: Callable[[], str], permission: str) -> None:
        try:
            self.add(State.PASS, name, check())
        except Exception as error:  # one broken check must not hide later ones
            # Tracebacks can repeat a remote credential; only log redacted text.
            logger.debug("%s failed: %s", name, self.redact(str(error)))
            self.add(State.FAIL, name, f"{str(error).rstrip('.')}. {permission}")

    @property
    def failed(self) -> bool:
        return any(result.state is State.FAIL for result in self.results)

    def summary(self) -> str:
        counts = Counter(result.state for result in self.results)
        return (
            f"{counts[State.PASS]} passed, {counts[State.FAIL]} failed, "
            f"{counts[State.NOT_VERIFIED]} not verified"
        )


@tool
def doctor_probe() -> str:
    """Confirm that the model can make the explicitly requested tool call."""
    return "ok"


def _host() -> GitHubHost:
    """Return the configured host, or github.com while the config file is
    invalid, which its own check reports."""
    try:
        return settings.github_host()
    except ValueError:
        return GITHUB_COM


def _parse_reference(url: str) -> IssueReference | RepositoryReference:
    if "/issues/" in url:
        return IssueReference.parse(url, _host())
    return RepositoryReference.parse(url, _host())


def _version(checklist: Checklist, executable: str) -> None:
    def version() -> str:
        # Imported lazily by the module, not inside a runtime scope: process is
        # patched here in tests just like the other git wrappers.
        # gh adds its release URL on a second line.
        return (
            process.run([executable, "--version"], timeout=10).strip().splitlines()[0]
        )

    checklist.run(
        f"{executable} installation",
        version,
        f"Install {executable} and make sure it is on PATH.",
    )


def _remember_provider_secrets(
    checklist: Checklist, loaded: Config | None = None
) -> None:
    providers = dict(builtin_providers())
    if loaded is not None:
        providers.update(loaded.providers)
    names = {
        "GH_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        "GITHUB_ENTERPRISE_TOKEN",
        *(p.api_key_env for p in providers.values() if p.api_key_env),
    }
    checklist.secrets.extend(value for name in names if (value := os.getenv(name)))


def _identity(checklist: Checklist) -> Account | None:
    account: Account | None = None

    def identify() -> str:
        nonlocal account
        account = settings.github_account()
        if isinstance(account, GitHubApp):
            return f"GitHub App {account.name()}"
        login = GitHub(account).current_user()
        variable = "GH_ENTERPRISE_TOKEN" if account.host.enterprise else "GH_TOKEN"
        source = variable if os.getenv(variable) else "gh auth login"
        return f"{login} ({source})"

    enterprise = _host().enterprise
    token = "GH_ENTERPRISE_TOKEN" if enterprise else "GH_TOKEN"
    login = "gh auth login --hostname <host>" if enterprise else "gh auth login"
    checklist.run(
        "GitHub identity",
        identify,
        f"Check {token} or run `{login}`; for an App, check app_id and app_key_file.",
    )
    return account


def _environment(checklist: Checklist, path: str) -> None:
    checklist.add(
        State.PASS,
        ".env",
        f"loaded from {path}"
        if path
        else "none found in the current directory or its parents",
    )


def _configuration(checklist: Checklist) -> Config | None:
    loaded: Config | None = None

    def load() -> str:
        nonlocal loaded
        loaded = settings.config()
        return f"valid: {settings.config_path()}"

    checklist.run("config file", load, "Correct the named setting in this file.")
    return loaded


def _retired_settings(checklist: Checklist) -> None:
    """Fail on each retired variable that is set; unset ones print nothing."""
    for name, replacement in settings.RETIRED.items():
        value = os.getenv(name)
        if not value:
            continue
        if name in _LIMIT_VARIABLES and not re.fullmatch(r"[1-9][0-9]*", value.strip()):
            checklist.add(
                State.FAIL,
                name,
                "retired variable has a value that is not a positive whole number; "
                f"remove it and set {replacement} instead",
            )
        else:
            checklist.add(
                State.FAIL,
                name,
                f"retired variable is set; remove it and set {replacement} instead",
            )


def _workspace(checklist: Checklist, loaded: Config | None) -> None:
    if loaded is None:
        checklist.add(
            State.NOT_VERIFIED,
            "workspace",
            "the config file is invalid, so its workspace cannot be checked",
        )
        return
    root = loaded.paths.workspace

    def probe() -> str:
        existed = root.is_dir()
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=root, prefix=".doctor-", delete=True
        ) as file:
            file.write(b"probe")
            file.flush()
        return f"{'writable' if existed else 'created and writable'}: {root}"

    checklist.run(
        "workspace",
        probe,
        "Make [paths] workspace creatable and writable by this user.",
    )


def _prompts(checklist: Checklist, loaded: Config | None) -> None:
    packaged = sorted(
        item.name
        for item in files("wonka.prompts").iterdir()
        if item.name.endswith(".md")
    )
    checklist.add(State.PASS, "packaged prompts", ", ".join(packaged))
    if loaded is None:
        checklist.add(
            State.NOT_VERIFIED,
            "prompt overrides",
            "the config file is invalid, so its prompt directory cannot be checked",
        )
        return
    root = loaded.paths.prompts
    if not root.is_dir():
        checklist.add(
            State.PASS, "prompt overrides", f"none; directory {root} does not exist"
        )
        return
    try:
        names = sorted(item.name for item in root.iterdir() if item.is_file())
    except OSError as error:
        checklist.add(
            State.FAIL, "prompt overrides", f"{root}: {error}; make it readable"
        )
        return
    matched = False
    for name in names:
        if name == SECURITY:
            checklist.add(
                State.FAIL,
                f"prompt override {name}",
                f"{root / name} is ignored; the security rules cannot be "
                "overridden, so delete it",
            )
        elif name in packaged:
            matched = True
            checklist.add(State.PASS, f"prompt override {name}", str(root / name))
        else:
            checklist.add(
                State.FAIL,
                f"prompt override {name}",
                f"unmatched filename in {root}; rename it to one of: "
                f"{', '.join(other for other in packaged if other != SECURITY)}",
            )
    if not matched and not names:
        checklist.add(State.PASS, "prompt overrides", f"none in {root}")


def _models(checklist: Checklist) -> dict[str, ModelSettings]:
    resolved: dict[str, ModelSettings] = {}
    try:
        resolved = settings.model_settings()
    except (OSError, ValueError) as error:
        checklist.add(
            State.NOT_VERIFIED,
            "model roles",
            f"{str(error).rstrip('.')}. "
            "Correct the config file before resolving role models.",
        )
        return resolved
    roles: dict[str, list[str]] = {}
    for role in ROLES:
        roles.setdefault(_role_detail(role, resolved[role]), []).append(role)
    for detail, names in roles.items():
        noun = "model role" if len(names) == 1 else "model roles"
        checklist.add(State.PASS, f"{noun} {', '.join(names)}", detail)
    return resolved


def _role_detail(role: str, model: ModelSettings) -> str:
    """Describe a role's model and settings; roles with the same text share a line."""
    name = model.label
    if model.profile and model.profile != model.label:
        name = f"profile {model.profile} ({model.label})"
    parts = [name, f"effort {model.reasoning_effort or 'not sent'}"]
    if role not in SINGLE_CALL_ROLES:
        parts.append(f"{model.max_agent_steps} steps")
    variable = model.provider.api_key_env
    if variable is None:
        status = "no provider key required"
    else:
        status = f"{variable} is {'set' if os.getenv(variable) else 'not set'}"
    return f"{', '.join(parts)}; {status}"


def _model_probes(checklist: Checklist, models: dict[str, ModelSettings]) -> None:
    distinct = {model.label: model for model in models.values()}
    for model in distinct.values():
        variable = model.provider.api_key_env
        if variable and not os.getenv(variable):
            checklist.add(
                State.FAIL,
                f"model probe {model.label}",
                f"{variable} is not set; add it to .env or export it before probing",
            )
            continue

        def probe(model: ModelSettings = model) -> str:
            response = (
                ModelFactory.create(model)
                # Not forced: Wonka's agents never force a tool, and providers
                # such as Moonshot refuse a forced tool while thinking.
                .bind_tools([doctor_probe])
                .invoke("Call the doctor_probe tool once and return no other text.")
            )
            calls = getattr(response, "tool_calls", None) or []
            if not any(call.get("name") == doctor_probe.name for call in calls):
                raise ValueError(
                    "response did not contain the required doctor_probe tool call; "
                    "choose a model that supports tool calling"
                )
            return "returned the requested doctor_probe tool call"

        try:
            checklist.add(State.PASS, f"model probe {model.label}", probe())
        except (ModelAuthenticationError, ModelPermissionDeniedError) as error:
            checklist.add(
                State.FAIL,
                f"model probe {model.label}",
                f"{variable or 'provider key'} was rejected: {error}; "
                "check its value and access",
            )
        except ModelNotFoundError as error:
            checklist.add(
                State.FAIL,
                f"model probe {model.label}",
                f"unknown model: {error}; choose a model available to "
                "this provider account",
            )
        except ModelTimeoutError as error:
            checklist.add(
                State.FAIL,
                f"model probe {model.label}",
                f"request timed out: {error}; retry or raise timeout_seconds",
            )
        except Exception as error:
            checklist.add(
                State.FAIL,
                f"model probe {model.label}",
                f"provider request failed: {error}; check the provider, "
                "model, and tool support",
            )


def _repository(
    checklist: Checklist,
    reference: IssueReference | RepositoryReference,
    account: Account | None,
) -> None:
    slug = reference.slug
    environment: dict[str, str] | None = None
    available = True
    if isinstance(account, GitHubApp):
        try:
            environment = account.environment(slug)
        except AppError as error:
            checklist.add(State.FAIL, "GitHub App repository installation", str(error))
            available = False
    elif account is not None:
        environment = account.environment(slug)
    if not available or account is None:
        for name in _repository_check_names(reference):
            checklist.add(
                State.NOT_VERIFIED,
                name,
                "GitHub authentication or App installation was not verified",
            )
    else:
        github = GitHub(account)
        if isinstance(reference, IssueReference):
            checklist.run(
                "issue read",
                lambda: _issue_detail(github, reference),
                "Grant read access to issues on this repository.",
            )
            checklist.run(
                "issue comments read",
                lambda: f"read {len(github.issue_comments(reference))} comments",
                "Grant read access to issues and their comments.",
            )
        branch: str | None = None

        def remote() -> str:
            nonlocal branch
            branch = default_branch(reference.clone_url, environment=environment)
            return f"clone access verified; default branch is {branch}"

        checklist.run(
            "repository clone access",
            remote,
            "Grant repository contents read access and check the URL and credentials.",
        )
        base = settings.base_branch()
        if base and branch is not None:

            def find_base(base: str = base) -> str:
                nonlocal branch
                branch = None
                if not remote_has_branch(
                    reference.clone_url, base, environment=environment
                ):
                    raise GitError(f"{slug} has no branch {base!r}")
                branch = base
                return f"base branch {base} exists"

            checklist.run(
                "base branch present",
                find_base,
                "Set [github] base_branch to a branch of the repository, or remove it.",
            )
        checklist.run(
            "pull requests read",
            lambda: f"read {len(github.pull_requests(slug))} open pull requests",
            "Grant pull requests read access on this repository.",
        )
        if branch is None:
            checklist.add(
                State.NOT_VERIFIED,
                "check runs read",
                "the base branch could not be found",
            )
            for name in ("uv.lock present", "uv.lock includes pytest"):
                checklist.add(
                    State.NOT_VERIFIED,
                    name,
                    "the base branch could not be found",
                )
        else:
            checklist.run(
                "check runs read",
                lambda branch=branch: (
                    f"read {len(github.checks(slug, branch))} check runs on {branch}"
                ),
                "Grant checks read access on this repository.",
            )
            lock: bytes | None = None

            def read_lock(branch: str = branch) -> str:
                nonlocal lock
                lock = github.contents(slug, "uv.lock", branch)
                return f"read and decoded uv.lock from {branch}"

            checklist.run(
                "uv.lock present",
                read_lock,
                "Commit uv.lock to the base branch and grant contents read access.",
            )
            if lock is None:
                checklist.add(
                    State.NOT_VERIFIED,
                    "uv.lock includes pytest",
                    "uv.lock could not be read",
                )
            else:
                checklist.run(
                    "uv.lock includes pytest",
                    lambda: _pytest_locked(lock or b""),
                    "Add pytest to the uv environment and commit the "
                    "regenerated uv.lock.",
                )
    checklist.add(
        State.NOT_VERIFIED,
        "push permission",
        "a read-only dry run cannot prove permission to push a branch",
    )
    checklist.add(
        State.NOT_VERIFIED,
        "pull request creation",
        "a read-only dry run cannot prove permission to create a pull request",
    )


def _repository_check_names(
    reference: IssueReference | RepositoryReference,
) -> tuple[str, ...]:
    issue = (
        ("issue read", "issue comments read")
        if isinstance(reference, IssueReference)
        else ()
    )
    base = ("base branch present",) if settings.base_branch() else ()
    return (
        *issue,
        "repository clone access",
        *base,
        "pull requests read",
        "check runs read",
        "uv.lock present",
        "uv.lock includes pytest",
    )


def _issue_detail(github: GitHub, reference: IssueReference) -> str:
    issue = github.issue_details(reference)
    return f"read issue #{reference.number}: {issue.title}"


def _pytest_locked(lock: bytes) -> str:
    try:
        parsed = tomllib.loads(lock.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ValueError(f"uv.lock is not readable TOML: {error}") from error
    packages = parsed.get("package")
    if not isinstance(packages, list) or not any(
        isinstance(package, dict) and package.get("name") == "pytest"
        for package in packages
    ):
        raise ValueError("uv.lock contains no package named pytest")
    return "uv.lock is valid TOML and contains pytest"


def local_checks(
    checklist: Checklist, dotenv: str
) -> tuple[Account | None, dict[str, ModelSettings]]:
    """Run every check that needs no repository and no model request.

    `wonka setup` ends with these too. Returns the GitHub account and each
    role's model, for the repository checks and model probes that follow.
    """
    _remember_provider_secrets(checklist)
    _environment(checklist, dotenv)
    loaded = _configuration(checklist)
    _remember_provider_secrets(checklist, loaded)
    _retired_settings(checklist)
    for executable in ("git", "gh", "uv"):
        _version(checklist, executable)
    account = _identity(checklist)
    _workspace(checklist, loaded)
    _prompts(checklist, loaded)
    return account, _models(checklist)


def run(args: argparse.Namespace) -> int:
    """Run all local checks and, with a URL, all read-only repository checks."""
    reference = _parse_reference(args.url) if args.url else None
    checklist = Checklist()
    logger.debug("doctor: starting read-only diagnostics")
    account, models = local_checks(checklist, args.dotenv)
    if args.models:
        _model_probes(checklist, models)
    if reference is not None:
        _repository(checklist, reference, account)
    logger.debug("doctor: finished with %d checks", len(checklist.results))
    print(checklist.summary())
    if reference is None:
        print("Add an issue or repository URL to check repository access too.")
    return int(checklist.failed)

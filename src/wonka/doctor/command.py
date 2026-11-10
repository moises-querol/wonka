"""Read-only diagnostics for local setup, models, and one repository."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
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

from wonka import sandbox, settings
from wonka.config import ROLES, SINGLE_CALL_ROLES, Config, RepositorySettings
from wonka.git import (
    GITHUB_COM,
    Account,
    AppError,
    GitError,
    GitHub,
    GitHubApp,
    GitHubHost,
    IssueReference,
    NotFoundError,
    RepositoryReference,
    default_branch,
    process,
    remote_has_branch,
)
from wonka.models import ModelFactory, ModelSettings
from wonka.prompts import SECURITY
from wonka.redact import redact
from wonka.toolchain import (
    CUSTOM,
    GO,
    NODE,
    NODE_LOCK,
    NODE_PACKAGE,
    PYTHON,
    names_commands,
    package_scripts,
    subfolders,
    uncovered,
    uncovered_warning,
    undetected,
)

logger = logging.getLogger(__name__)


class State(Enum):
    PASS = "PASS"  # noqa: S105 - checklist status, not a credential
    FAIL = "FAIL"
    NOT_VERIFIED = "NOT VERIFIED"
    # Worth a look, but Wonka can still work.
    WARN = "WARN"


@dataclass(frozen=True)
class Result:
    state: State
    name: str
    detail: str


class Checklist:
    """Collect every result instead of stopping at the first failed check."""

    def __init__(self) -> None:
        self.results: list[Result] = []

    def add(self, state: State, name: str, detail: str) -> None:
        result = Result(state, name, redact(detail))
        self.results.append(result)
        print(f"[{result.state.value}] {result.name}: {result.detail}")
        logger.debug("%s: %s", result.name, result.detail)

    def run(self, name: str, check: Callable[[], str], permission: str) -> None:
        try:
            self.add(State.PASS, name, check())
        except Exception as error:  # one broken check must not hide later ones
            # Tracebacks can repeat a remote credential; only log redacted text.
            logger.debug("%s failed: %s", name, redact(str(error)))
            self.add(State.FAIL, name, f"{str(error).rstrip('.')}. {permission}")

    @property
    def failed(self) -> bool:
        return any(result.state is State.FAIL for result in self.results)

    def summary(self) -> str:
        counts = Counter(result.state for result in self.results)
        warned = f", {counts[State.WARN]} warned" if counts[State.WARN] else ""
        return (
            f"{counts[State.PASS]} passed, {counts[State.FAIL]} failed, "
            f"{counts[State.NOT_VERIFIED]} not verified{warned}"
        )


@tool
def doctor_probe() -> str:
    """Confirm that the model can make the explicitly requested tool call."""
    return "ok"


def _host() -> GitHubHost:
    """Return the configured host, or github.com while the config file is invalid.

    The config file's own check reports why it is invalid.
    """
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
        # gh adds its release URL on a second line.
        return (
            process.run([executable, "--version"], timeout=10).strip().splitlines()[0]
        )

    checklist.run(
        f"{executable} installation",
        version,
        f"Install {executable} and make sure it is on PATH.",
    )


def _identity(checklist: Checklist) -> Account | None:
    account: Account | None = None

    def identify() -> str:
        nonlocal account
        account = settings.github_account()
        if isinstance(account, GitHubApp):
            return f"GitHub App {account.name()}"
        login = GitHub(account).current_user()
        variable = account.host.token_variable
        source = variable if os.getenv(variable) else "gh auth login"
        return f"{login} ({source})"

    host = _host()
    login = "gh auth login --hostname <host>" if host.enterprise else "gh auth login"
    checklist.run(
        "GitHub identity",
        identify,
        f"Check {host.token_variable} or run `{login}`; for an App, check app_id "
        "and app_key_file.",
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
    for name in names:
        if name == SECURITY:
            checklist.add(
                State.FAIL,
                f"prompt override {name}",
                f"{root / name} is ignored; the security rules cannot be "
                "overridden, so delete it",
            )
        elif name in packaged:
            checklist.add(State.PASS, f"prompt override {name}", str(root / name))
        else:
            checklist.add(
                State.FAIL,
                f"prompt override {name}",
                f"unmatched filename in {root}; rename it to one of: "
                f"{', '.join(other for other in packaged if other != SECURITY)}",
            )
    if not names:
        checklist.add(State.PASS, "prompt overrides", f"none in {root}")


def _sandbox(checklist: Checklist, loaded: Config | None) -> None:
    """Report where the repository's own code runs, and check each set image.

    Python runs on this machine without `[toolchains.python] image`; Go and
    Node run in their built-in images, which a run pulls when it needs them.
    """
    if loaded is None:
        checklist.add(
            State.NOT_VERIFIED,
            "sandbox",
            "the config file is invalid, so its [toolchains] images cannot be checked",
        )
        return
    if PYTHON not in loaded.toolchain_images:
        checklist.add(
            State.PASS, "sandbox", "Python code runs on the host; Go and Node in podman"
        )
    for name, image in loaded.toolchain_images.items():
        checklist.run(
            f"{name} sandbox image",
            lambda image=image: sandbox.pull(image),
            f"Install podman, check [toolchains.{name}] image, and make its "
            "package public or run `podman login` for its registry.",
        )
        checklist.run(
            f"{name} sandbox",
            lambda image=image: sandbox.probe(image),
            f"Install podman, pull [toolchains.{name}] image, and confirm it "
            "stays offline.",
        )


LEFTOVER_CONTAINERS = "leftover sandbox containers"


def _leftover_containers(checklist: Checklist, loaded: Config | None) -> None:
    """Report what `podman ps` lists: leftovers fail, and so does no listing.

    A container of the image without Wonka's label is only named, as it may be
    a person's own, and Wonka never removes it.
    """
    if loaded is None:
        checklist.add(
            State.NOT_VERIFIED,
            LEFTOVER_CONTAINERS,
            "the config file is invalid, so its sandbox containers cannot be listed",
        )
        return
    images = tuple(loaded.toolchain_images.values())
    # Without podman and an image of its own, only Python runs, on the host.
    if not images and shutil.which("podman") is None:
        return
    try:
        listed = sandbox.list_containers()
    except sandbox.SandboxError as error:
        checklist.add(
            State.FAIL,
            LEFTOVER_CONTAINERS,
            f"{error}. Check that podman is installed and `podman ps` works.",
        )
        return

    def list_leftovers() -> str:
        leftovers = [
            f"{found.identifier} ({found.state}) of {found.issue}"
            for found in listed
            if found.issue and not sandbox.issue_in_use(found.issue)
        ]
        if leftovers:
            raise ValueError(
                f"left behind by a killed run or a reboot: {', '.join(leftovers)}"
            )
        unlabelled = [
            f"{found.identifier} ({found.state})"
            for found in listed
            if not found.issue
            and any(sandbox.runs_image(found, image) for image in images)
        ]
        if unlabelled:
            return (
                f"none; of {', '.join(images)} without Wonka's label: "
                f"{', '.join(unlabelled)}"
            )
        return "none"

    checklist.run(
        LEFTOVER_CONTAINERS,
        list_leftovers,
        "Remove them with `wonka clean`.",
    )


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


def _probe(model: ModelSettings) -> str:
    """Ask a model for one tool call, to show it has a working key and tools."""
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


def model_probes(checklist: Checklist, models: dict[str, ModelSettings]) -> None:
    distinct = {model.label: model for model in models.values()}
    for model in distinct.values():
        name = f"model probe {model.label}"
        variable = model.provider.api_key_env
        if variable and not os.getenv(variable):
            checklist.add(
                State.FAIL,
                name,
                f"{variable} is not set; add it to .env or export it before probing",
            )
            continue
        try:
            checklist.add(State.PASS, name, _probe(model))
        except (ModelAuthenticationError, ModelPermissionDeniedError) as error:
            checklist.add(
                State.FAIL,
                name,
                f"{variable or 'provider key'} was rejected: {error}; "
                "check its value and access",
            )
        except ModelNotFoundError as error:
            checklist.add(
                State.FAIL,
                name,
                f"unknown model: {error}; choose a model available to "
                "this provider account",
            )
        except ModelTimeoutError as error:
            checklist.add(
                State.FAIL,
                name,
                f"request timed out: {error}; retry or raise timeout_seconds",
            )
        except Exception as error:
            checklist.add(
                State.FAIL,
                name,
                f"provider request failed: {error}; check the provider, "
                "model, and tool support",
            )


def _credentials(
    checklist: Checklist, slug: str, account: Account | None
) -> dict[str, str] | None:
    """Return the variables that reach the repository, or None when none can."""
    if account is None:
        return None
    try:
        return account.environment(slug)
    except AppError as error:
        checklist.add(State.FAIL, "GitHub App repository installation", str(error))
        return None


def _repository(
    checklist: Checklist,
    reference: IssueReference | RepositoryReference,
    account: Account | None,
) -> None:
    environment = _credentials(checklist, reference.slug, account)
    if account is None or environment is None:
        for name in _repository_check_names(reference):
            checklist.add(
                State.NOT_VERIFIED,
                name,
                "GitHub authentication or App installation was not verified",
            )
    else:
        _repository_reads(checklist, GitHub(account), reference, environment)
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


def _repository_reads(
    checklist: Checklist,
    github: GitHub,
    reference: IssueReference | RepositoryReference,
    environment: dict[str, str],
) -> None:
    slug = reference.slug
    if isinstance(reference, IssueReference):
        checklist.run(
            "issue read",
            lambda: (
                f"read issue #{reference.number}: "
                f"{github.issue_details(reference).title}"
            ),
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
        for name in ("check runs read", *_LOCK_CHECK_NAMES, *_FOLDER_CHECK_NAMES):
            checklist.add(
                State.NOT_VERIFIED, name, "the base branch could not be found"
            )
        return
    checklist.run(
        "check runs read",
        lambda branch=branch: (
            f"read {len(github.checks(slug, branch))} check runs on {branch}"
        ),
        "Grant checks read access on this repository.",
    )
    folders = _folder_checks(checklist, github, slug, branch)
    root = _lock_checks(checklist, github, slug, branch, folders or {})
    if folders is not None:
        kinds = {*folders.values(), *([root] if root else [])}
        _languages_check(checklist, github, slug, kinds)


_FOLDERS_CHECK = "toolchain folders"
_LANGUAGES_CHECK = "languages have toolchains"
_FOLDER_CHECK_NAMES = (_FOLDERS_CHECK, _LANGUAGES_CHECK)


def _folder_checks(
    checklist: Checklist, github: GitHub, slug: str, branch: str
) -> dict[str, str] | None:
    """Report the toolchain of each folder other than the root, from the branch.

    Returns them by folder, or None when the branch's files cannot be listed.
    """
    try:
        paths = github.tree(slug, branch)
    except GitError as error:
        checklist.add(
            State.FAIL,
            _FOLDERS_CHECK,
            f"{error}. Grant contents read access on this repository.",
        )
        checklist.add(
            State.NOT_VERIFIED, _LANGUAGES_CHECK, "the branch's files are unknown"
        )
        return None
    section = settings.repositories().get(slug, RepositorySettings())
    folders = subfolders(paths, section.folders)
    detail = ", ".join(f"{folder}/ ({name})" for folder, name in folders.items())
    checklist.add(State.PASS, _FOLDERS_CHECK, detail or "none outside the root")
    return folders


def _languages_check(
    checklist: Checklist, github: GitHub, slug: str, kinds: set[str]
) -> None:
    """Warn about a language GitHub counts that none of the toolchains runs."""
    try:
        languages = github.languages(slug)
    except GitError as error:
        checklist.add(State.NOT_VERIFIED, _LANGUAGES_CHECK, str(error))
        return
    missing = uncovered(languages, kinds)
    if missing:
        checklist.add(State.WARN, _LANGUAGES_CHECK, uncovered_warning(slug, missing))
        return
    checklist.add(
        State.PASS, _LANGUAGES_CHECK, f"{', '.join(languages) or 'none'} counted"
    )


# The lock files that name a repository's toolchain, and the checks of theirs.
_PYTHON_LOCK = "uv.lock"
_GO_LOCK = "go.sum"
_GO_MODULE = "go.mod"
_TOOLCHAIN_CHECK = "toolchain detected"
_TEST_SCRIPT_CHECK = f"{NODE_PACKAGE} has a test script"


def _present_check(name: str) -> str:
    """Return the name of the check that says a base-branch file is there."""
    return f"{name} present"


_PYTHON_LOCK_PRESENT = _present_check(_PYTHON_LOCK)
_PYTEST_CHECK = f"{_PYTHON_LOCK} includes pytest"
_GO_LOCK_PRESENT = _present_check(_GO_LOCK)
_NODE_LOCK_PRESENT = _present_check(NODE_LOCK)
_LOCK_CHECK_NAMES = (
    _PYTHON_LOCK_PRESENT,
    _PYTEST_CHECK,
    _GO_LOCK_PRESENT,
    _NODE_LOCK_PRESENT,
    _TEST_SCRIPT_CHECK,
)


@dataclass(frozen=True)
class _BaseFile:
    """A base-branch file: its contents, or that it could not be read."""

    content: bytes | None = None
    unreadable: bool = False

    @property
    def found(self) -> bool:
        """Whether the file is there, or failed to read: either ends the search."""
        return self.unreadable or self.content is not None


def _lock_checks(
    checklist: Checklist,
    github: GitHub,
    slug: str,
    branch: str,
    folders: dict[str, str],
) -> str | None:
    """Check the lock file of the toolchain the base branch's root files name.

    `uv.lock` means Python and must include pytest; `go.sum` means Go and must
    be readable, though a Go module without dependencies has only its `go.mod`;
    `package-lock.json` means Node, whose package.json must define the test
    script `npm test` runs unless another folder's toolchain has tests. With
    none of them, the repository's section must name its commands, or
    `folders` hold a toolchain. Returns the root's toolchain kind, if any.
    """
    uv_lock = _base_file(checklist, github, slug, _PYTHON_LOCK, branch)
    if uv_lock.found:
        if uv_lock.content is not None:
            lock = uv_lock.content
            checklist.run(
                _PYTEST_CHECK,
                lambda: _pytest_locked(lock),
                "Add pytest to the uv environment and commit the regenerated uv.lock.",
            )
        return PYTHON
    for name in (_GO_LOCK, _GO_MODULE):
        if _base_file(checklist, github, slug, name, branch).found:
            return GO
    section = settings.repositories().get(slug, RepositorySettings())
    node_lock = _base_file(checklist, github, slug, NODE_LOCK, branch)
    if node_lock.found:
        # Another folder's tests, such as a Python root's, spare it a test script.
        if node_lock.content is not None and section.test is None and not folders:
            checklist.run(
                _TEST_SCRIPT_CHECK,
                lambda: _test_script(github, slug, branch),
                f"Add scripts.test to {NODE_PACKAGE} for npm test to run, or set "
                f'test in [repositories."{slug}"].',
            )
        return NODE
    if names_commands(section):
        checklist.add(State.PASS, _TOOLCHAIN_CHECK, f'named in [repositories."{slug}"]')
        return CUSTOM
    if folders:
        listed = ", ".join(f"{folder}/" for folder in folders)
        checklist.add(State.PASS, _TOOLCHAIN_CHECK, f"none at the root; in {listed}")
        return None
    has_package = _base_file(checklist, github, slug, NODE_PACKAGE, branch).found
    checklist.add(
        State.FAIL, _TOOLCHAIN_CHECK, undetected(slug, has_package=has_package)
    )
    return None


def _test_script(github: GitHub, slug: str, branch: str) -> str:
    """Report the test script of the base branch's package.json, or raise."""
    scripts = package_scripts(github.contents(slug, NODE_PACKAGE, branch).decode())
    if not scripts.get("test"):
        raise ValueError(f"{NODE_PACKAGE} defines no scripts.test")
    return f"{NODE_PACKAGE} defines scripts.test: {scripts['test']}"


def _base_file(
    checklist: Checklist, github: GitHub, slug: str, name: str, branch: str
) -> _BaseFile:
    """Read one file of the base branch, reporting it when it is there or fails.

    An absent file is reported nowhere, so a Go repository's missing `uv.lock`
    is not a failure.
    """
    try:
        content = github.contents(slug, name, branch)
    except NotFoundError:
        return _BaseFile()
    except GitError as error:
        checklist.add(
            State.FAIL,
            _present_check(name),
            f"{str(error).rstrip('.')}. Commit {name} to the base branch and "
            "grant contents read access.",
        )
        return _BaseFile(unreadable=True)
    checklist.add(
        State.PASS, _present_check(name), f"read and decoded {name} from {branch}"
    )
    return _BaseFile(content=content)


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
        *_LOCK_CHECK_NAMES,
        *_FOLDER_CHECK_NAMES,
    )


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
    _environment(checklist, dotenv)
    loaded = _configuration(checklist)
    for executable in ("git", "gh", "uv"):
        _version(checklist, executable)
    account = _identity(checklist)
    _workspace(checklist, loaded)
    _prompts(checklist, loaded)
    _sandbox(checklist, loaded)
    _leftover_containers(checklist, loaded)
    return account, _models(checklist)


def run(args: argparse.Namespace) -> int:
    """Run all local checks and, with a URL, all read-only repository checks."""
    reference = _parse_reference(args.url) if args.url else None
    checklist = Checklist()
    logger.debug("doctor: starting read-only diagnostics")
    account, models = local_checks(checklist, args.dotenv)
    if args.models:
        model_probes(checklist, models)
    if reference is not None:
        _repository(checklist, reference, account)
    logger.debug("doctor: finished with %d checks", len(checklist.results))
    print(checklist.summary())
    if reference is None:
        print("Add an issue or repository URL to check repository access too.")
    return int(checklist.failed)

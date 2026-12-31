"""Read-only diagnostics for local setup, models, and one repository."""

from __future__ import annotations

import argparse
import ipaddress
import logging
import os
import shutil
import tempfile
from collections.abc import Callable
from importlib.resources import files
from pathlib import Path
from urllib.parse import urlparse

from langchain_core.exceptions import (
    ModelAuthenticationError,
    ModelNotFoundError,
    ModelPermissionDeniedError,
    ModelTimeoutError,
)
from langchain_core.tools import tool

from wonka import sandbox, services, settings
from wonka.config import ROLES, SINGLE_CALL_ROLES, Config, RetentionSettings
from wonka.dependencies import crates, goproxy, npm, pypi
from wonka.dependencies.osv import OSV_URL, known_reports
from wonka.doctor import mounts
from wonka.doctor.checklist import Checklist, State
from wonka.doctor.repository import check_repository
from wonka.git import (
    GITHUB_COM,
    ISSUE_FORM,
    REPOSITORY_FORM,
    Account,
    GitError,
    GitHub,
    GitHubApp,
    GitHubHost,
    IssueReference,
    RepositoryReference,
    process,
)
from wonka.lockfiles.model import Package, PackageVersion
from wonka.model_errors import explained
from wonka.models import ModelFactory
from wonka.prompts import SECURITY
from wonka.providers import ModelSettings
from wonka.store import DATABASE
from wonka.toolchain import GO, NODE, PYTHON, RUST, ToolchainError, fill_version

logger = logging.getLogger(__name__)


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


def _parse_reference(text: str) -> IssueReference | RepositoryReference:
    """Read the issue or repository a person typed, in short form or as a URL."""
    host = _host()
    for read in (IssueReference.read, RepositoryReference.read):
        try:
            return read(text, host)
        except ValueError:
            continue
    raise ValueError(
        f"Not an issue or a repository on {host.web_url}: {text}. Expected "
        f"{ISSUE_FORM}, {REPOSITORY_FORM}, or the URL of either."
    )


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


def retention_summary(retention: RetentionSettings) -> str:
    """Say what `[retention]` keeps of a finished issue, in a few words."""
    if retention == RetentionSettings(0, 0, lessons=False):
        return "zero retention"
    # A clone goes with its records at the latest.
    clone_days = min(retention.clone_days, retention.record_days)
    clones = (
        "clones deleted when an issue finishes"
        if clone_days == 0
        else f"clones kept {clone_days} days"
    )
    records = (
        "records deleted when an issue finishes"
        if retention.record_days == 0
        else f"records kept {retention.record_days} days"
    )
    lessons = "lessons kept" if retention.lessons else "no lessons"
    return f"{clones}, {records}, {lessons}"


def _retention(checklist: Checklist, loaded: Config | None) -> None:
    if loaded is not None:
        checklist.add(State.PASS, "retention", retention_summary(loaded.retention))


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


def _checked_images(loaded: Config) -> dict[str, str]:
    """Return the images doctor pulls and probes, by toolchain: Python's.

    The other toolchains' images take the version a repository declares, so a
    run pulls them; `wonka doctor <url>` names the ones a repository resolves to.
    """
    python = loaded.toolchains[PYTHON]
    where = f"[toolchains.{PYTHON}]"
    return {PYTHON: fill_version(python.image, python.default_version, where, where)}


# The variable that points the Podman client at a socket, such as the host
# user's socket mounted into Wonka's own container.
CONTAINER_HOST = "CONTAINER_HOST"
# Podman writes the first into every container it starts, Docker the second.
CONTAINER_MARKERS = (Path("/run/.containerenv"), Path("/.dockerenv"))


def _in_a_container() -> bool:
    """Whether Wonka itself runs in a Podman or Docker container."""
    return any(marker.exists() for marker in CONTAINER_MARKERS)


HOST_MOUNTS = "host mounts"


def _host_mounts(checklist: Checklist, loaded: Config | None) -> None:
    """In a container, check the workspace and the database are on mounts
    from the host, since everything else is deleted with the container."""
    if not _in_a_container():
        return
    if loaded is None:
        checklist.add(
            State.NOT_VERIFIED,
            HOST_MOUNTS,
            "the config file is invalid, so its paths cannot be checked",
        )
        return
    try:
        listed = mounts.mounts(mounts.MOUNTINFO.read_text(encoding="utf-8"))
    except OSError as error:
        checklist.add(
            State.NOT_VERIFIED, HOST_MOUNTS, f"cannot read {mounts.MOUNTINFO}: {error}"
        )
        return
    paths = {
        "[paths] workspace": loaded.paths.workspace,
        "[paths] database": loaded.paths.database or loaded.paths.workspace / DATABASE,
    }
    lost = []
    for name, path in paths.items():
        mount = mounts.covering(path, listed)
        if mount is None or not mount.from_host:
            lost.append(f"{name} {path}")
    if lost:
        checklist.add(
            State.FAIL,
            HOST_MOUNTS,
            f"{' and '.join(lost)} {'is' if len(lost) == 1 else 'are'} not on "
            "a mount from the host, so removing the container deletes what Wonka "
            "keeps there. Mount each path from the host at the same path, with "
            "`-v <path>:<path>`.",
        )
        return
    checklist.add(
        State.PASS,
        HOST_MOUNTS,
        "the workspace and the database are on mounts from the host",
    )


def _podman_problem() -> str | None:
    """Say why no sandbox can start here, or None when podman can start one.

    In a container, podman can only start the sandboxes next to it, through a
    socket of the host that CONTAINER_HOST names.
    """
    if not os.getenv(CONTAINER_HOST) and _in_a_container():
        return (
            f"Wonka runs in a container and {CONTAINER_HOST} is not set, so "
            "podman cannot start a sandbox next to it. Mount the host user's "
            f"Podman socket and set {CONTAINER_HOST} to it."
        )
    if shutil.which("podman") is None:
        return (
            "podman is not installed, and every repository's code runs in a "
            "Podman container. Install podman and passt."
        )
    return None


def _sandbox(checklist: Checklist, loaded: Config | None) -> None:
    """Check that podman can start a sandbox, then pull and probe each image.

    Every repository's code runs in Podman, whose rootless network needs passt.
    With CONTAINER_HOST set, podman runs them through that socket instead.
    """
    if loaded is None:
        checklist.add(
            State.NOT_VERIFIED,
            "sandbox",
            "the config file is invalid, so its [toolchains] images cannot be checked",
        )
        return
    problem = _podman_problem()
    if problem is not None:
        checklist.add(State.FAIL, "sandbox", problem)
        return
    socket = os.getenv(CONTAINER_HOST)
    checklist.add(
        State.PASS,
        "sandbox",
        f"every repository's code runs in podman through {CONTAINER_HOST} {socket}"
        if socket
        else "every repository's code runs in podman",
    )
    runtime = loaded.sandbox.runtime
    if runtime:
        checklist.run(
            "sandbox runtime",
            lambda: sandbox.check_runtime(runtime),
            "Install it where podman finds it, or fix or remove [sandbox] runtime.",
        )
    proxy = loaded.sandbox.install_proxy
    if proxy:
        checklist.run(
            "sandbox install proxy",
            lambda: sandbox.check_install_proxy(proxy),
            "Install passt, or a newer one, or remove [sandbox] install_proxy.",
        )
    try:
        images = _checked_images(loaded)
    except ToolchainError as error:
        checklist.add(State.FAIL, f"{PYTHON} sandbox image", str(error))
        return
    for name, image in images.items():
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


# What each registry is asked, by its name and address: a well-known release,
# which for OSV has known reports, so that both of its requests are made.
_SOURCES: dict[tuple[str, str], Callable[[], object]] = {
    ("OSV", OSV_URL): lambda: known_reports([Package(PYTHON, "requests", "2.31.0")]),
    ("PyPI", pypi.PYPI_URL): lambda: pypi.check_reachable(
        PackageVersion(PYTHON, "requests", "2.31.0")
    ),
    ("npm", npm.NPM_URL): lambda: npm.check_reachable(
        PackageVersion(NODE, "semver", "7.6.0")
    ),
    ("Go modules", goproxy.PROXY_URL): lambda: goproxy.check_reachable(
        PackageVersion(GO, "golang.org/x/text", "v0.14.0")
    ),
    ("crates.io", crates.INDEX_URL): lambda: crates.check_reachable(
        PackageVersion(RUST, "cfg-if", "1.0.0")
    ),
}


def _package_sources(checklist: Checklist, loaded: Config | None) -> None:
    """Check that this host can ask about packages, before an issue needs it."""
    for (name, url), ask in _SOURCES.items():

        def answers(ask: Callable[[], object] = ask, url: str = url) -> str:
            ask()
            return f"{url} answers"

        if loaded is None:
            checklist.add(
                State.NOT_VERIFIED,
                name,
                "the config file is invalid, so its [dependencies] cannot be read",
            )
        elif loaded.dependencies.new_packages == "never":
            checklist.add(
                State.NOT_VERIFIED,
                name,
                'not needed: [dependencies] new_packages is "never"',
            )
        else:
            checklist.run(
                name,
                answers,
                f"Let this host reach {url}: without it new packages fail their "
                'checks. Or set [dependencies] new_packages = "never".',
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
    # When podman cannot start a sandbox, the sandbox check already fails.
    if _podman_problem() is not None:
        return
    try:
        images = tuple(_checked_images(loaded).values())
    except ToolchainError:
        # The sandbox check already fails on it.
        images = ()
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


def _services(checklist: Checklist) -> None:
    """Report the systemd units that run Wonka; having none is fine."""
    name = "background services"
    units = services.installed()
    if not units:
        checklist.add(
            State.PASS,
            name,
            "your crontab runs `wonka work`"
            if services.cron_runs_work()
            else "none; `wonka setup` can install the systemd units",
        )
        return
    try:
        problems = services.problems(units)
    except GitError as error:
        checklist.add(State.NOT_VERIFIED, name, f"systemd does not answer: {error}")
        return
    checklist.add(
        State.WARN if problems else State.PASS,
        name,
        "; ".join(problems) or f"systemd runs {', '.join(units)}",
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
        if _on_this_machine(model.provider.base_url):
            status += " (local)"
    else:
        status = f"{variable} is {'set' if os.getenv(variable) else 'not set'}"
    return f"{', '.join(parts)}; {status}"


def _on_this_machine(base_url: str | None) -> bool:
    """Whether a provider's URL points at this machine, as Ollama's does."""
    host = urlparse(base_url or "").hostname
    if host is None:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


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
    _host_mounts(checklist, loaded)
    _retention(checklist, loaded)
    _prompts(checklist, loaded)
    _sandbox(checklist, loaded)
    _leftover_containers(checklist, loaded)
    _package_sources(checklist, loaded)
    _services(checklist)
    return account, _models(checklist)


@explained
def run(args: argparse.Namespace) -> int:
    """Run all local checks and, with a URL, all read-only repository checks."""
    reference = _parse_reference(args.url) if args.url else None
    checklist = Checklist()
    logger.debug("doctor: starting read-only diagnostics")
    account, models = local_checks(checklist, args.dotenv)
    if args.models:
        model_probes(checklist, models)
    if reference is not None:
        check_repository(checklist, reference, account)
    logger.debug("doctor: finished with %d checks", len(checklist.results))
    print(checklist.summary())
    if reference is None:
        print("Add an issue or repository URL to check repository access too.")
    return int(checklist.failed)

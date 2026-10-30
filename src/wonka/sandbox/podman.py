"""Running a clone's code in one disposable rootless Podman container per command.

Each container has no network, except for the install, which reaches the
internet but not the host's own addresses; it sees only the clone, with its
`.git` read-only, and starts with only a short allowlist of variables.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from wonka.settings import serve_workers, workspace_root
from wonka.workspace import lock_held

logger = logging.getLogger(__name__)
# The label every container that runs a clone's code carries, so a killed run
# or a reboot leaves containers Wonka can find and remove again.
ISSUE_LABEL = "io.wonka.issue"
_ERROR_TAIL_CHARS = 2000
# The install downloads packages without pasta mapping the host's gateway, so
# it cannot reach a service listening on the host's own addresses.
_INSTALL_NETWORK = "--network=pasta:--no-map-gw"
# What one container may use, so a runaway test cannot take the whole machine.
_SANDBOX_LIMITS = ("--memory=4g", "--pids-limit=512")
_MIN_CPUS = 2
# The image's own folders; the host's PATH never reaches the container.
_SANDBOX_PATHS = ("/usr/local/bin", "/usr/bin", "/bin")
# The container's own HOME, a tmpfs inside it, never a folder of the host.
_SANDBOX_HOME = "/tmp"  # noqa: S108
# The uv cache of a repository, shared by its issues inside the workspace.
_UV_CACHE_DIRECTORY = ".uv-cache"
# Podman's exit code when it cannot run a container at all, such as a missing
# image, which would otherwise read as the exit code of the code under test.
_PODMAN_ERROR_EXIT_CODE = 125
# The same for a command the container could not start: `--init` reports it with
# exit code 1, so only its own message tells it from the code under test failing.
_COMMAND_NOT_STARTED_MESSAGE = "failed to exec pid1"
# How much longer than a container's own limit Wonka waits for podman to return.
_PODMAN_GRACE_SECONDS = 30
_PROBE_TIMEOUT_SECONDS = 60
_PROBE_RAN = "ran"
# Prints once it runs, then exits 0 only when the network is out of reach.
_PROBE_SCRIPT = (
    "import socket\n"
    "print('ran')\n"
    "try:\n"
    "    socket.create_connection(('1.1.1.1', 443), timeout=5)\n"
    "except OSError:\n"
    "    raise SystemExit(0)\n"
    "raise SystemExit(1)\n"
)


class SandboxError(ValueError):
    """Podman could not run a command, so it says nothing about the code.

    It stops the run: an agent cannot fix it, unlike a refused tool call.
    """


def _cpu_limit() -> int:
    """Return the CPUs of one container: the host's share per issue at once."""
    return max(_MIN_CPUS, (os.cpu_count() or _MIN_CPUS) // serve_workers())


def _sandbox_variables(repository: Path | None) -> dict[str, str]:
    """Return every variable a container starts with, and nothing else.

    The host's PATH and credentials stay out; the clone's own tools, when it
    has an environment, come before the image's.
    """
    paths = [*_SANDBOX_PATHS]
    if repository is not None and (repository / ".venv" / "bin").is_dir():
        paths.insert(0, str(repository / ".venv" / "bin"))
    return {
        "HOME": _SANDBOX_HOME,
        "PATH": os.pathsep.join(paths),
        "PYTHONDONTWRITEBYTECODE": "1",
        # `--cpus` does not change how many CPUs the container sees, so `-n auto`
        # would otherwise start a worker for every CPU of the host.
        "PYTEST_XDIST_AUTO_NUM_WORKERS": str(_cpu_limit()),
    }


def _issue_identity(repository: Path) -> str:
    """Return the `owner/repository/number` of the issue folder holding the clone."""
    issue = repository.parent
    return f"{issue.parent.parent.name}/{issue.parent.name}/{issue.name}"


def _sandbox_command(
    image: str,
    command: list[str],
    variables: Mapping[str, str],
    *,
    timeout: int,
    repository: Path | None = None,
    network: bool = False,
    cache: Path | None = None,
) -> list[str]:
    """Return the whole podman command that runs one disposable container.

    The clone is mounted at its host path, writable, and its `.git` above that
    path again read-only, so the code under test cannot rewrite its history.
    Podman itself stops the container at `timeout`, whatever happens to Wonka,
    and keeps the host's proxy variables, which it would pass on, out of it.
    A container that runs a clone's code carries the issue's label.
    """
    arguments = [
        "podman",
        "run",
        "--rm",
        "--init",
        "--read-only",
        "--userns=keep-id",
        _INSTALL_NETWORK if network else "--network=none",
        *_SANDBOX_LIMITS,
        f"--cpus={_cpu_limit()}",
        "--http-proxy=false",
        f"--timeout={timeout}",
        "--tmpfs",
        _SANDBOX_HOME,
    ]
    if repository is not None:
        arguments += [
            "--label",
            f"{ISSUE_LABEL}={_issue_identity(repository)}",
            "--volume",
            f"{repository}:{repository}:rw",
            "--volume",
            f"{repository / '.git'}:{repository / '.git'}:ro",
        ]
    if cache is not None:
        arguments += ["--volume", f"{cache}:{cache}:rw"]
    if repository is not None:
        arguments += ["--workdir", str(repository)]
    for name, value in variables.items():
        arguments += ["--env", f"{name}={value}"]
    return [*arguments, image, *command]


def _podman_run(
    arguments: list[str], image: str, timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run podman, raising SandboxError for podman's own failures.

    A container stopped at `timeout` raises `subprocess.TimeoutExpired`, as a
    process on the host does. Podman inherits the host environment it needs for
    rootless storage; the container itself only gets the variables passed with
    `--env`.
    """
    logger.debug("$ %s", shlex.join(arguments))
    started = time.monotonic()
    try:
        result = subprocess.run(  # noqa: S603
            arguments,
            text=True,
            capture_output=True,
            timeout=timeout + _PODMAN_GRACE_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        logger.debug("sandbox: podman did not return after %d seconds", timeout)
        raise
    except FileNotFoundError as error:
        raise SandboxError(
            "podman is required to run the repository's code in the [sandbox] "
            "image: install podman, or remove `image` from [sandbox]."
        ) from error
    elapsed = time.monotonic() - started
    logger.debug(
        "sandbox: container ended after %.1f seconds, exit code %d",
        elapsed,
        result.returncode,
    )
    # The exit code of a container stopped at `--timeout` differs by version.
    if elapsed >= timeout:
        raise subprocess.TimeoutExpired(
            arguments, timeout, output=result.stdout, stderr=result.stderr
        )
    if _podman_failed(result):
        detail = result.stderr[-_ERROR_TAIL_CHARS:].strip()
        problem = f": {detail}" if detail else ""
        raise SandboxError(
            f"podman could not run the image {image!r}{problem}. Check that "
            "the image is present locally, such as with `make image-python`, "
            "and holds the tools the repository needs."
        )
    return result


def _podman_failed(result: subprocess.CompletedProcess[str]) -> bool:
    """Whether podman, not the code in the container, gave this exit code."""
    return result.returncode == _PODMAN_ERROR_EXIT_CODE or (
        result.returncode != 0 and _COMMAND_NOT_STARTED_MESSAGE in result.stderr
    )


def probe(image: str) -> str:
    """Check that a container of the image runs and cannot reach the network.

    Returns what `wonka doctor` reports; raises ValueError when the image
    cannot be started or, worse, still reaches the network.
    """
    arguments = _sandbox_command(
        image,
        ["python", "-c", _PROBE_SCRIPT],
        _sandbox_variables(None),
        timeout=_PROBE_TIMEOUT_SECONDS,
    )
    result = _podman_run(arguments, image, _PROBE_TIMEOUT_SECONDS)
    if _PROBE_RAN not in result.stdout:
        raise ValueError(
            "the image could not run python to test its network: "
            f"{result.stderr[-_ERROR_TAIL_CHARS:]}"
        )
    if result.returncode:
        raise ValueError(
            "the image reached the network although it ran with "
            "--network=none, so it does not keep the repository's code offline"
        )
    return "runs with --network=none and cannot reach the network"


def sync(
    repository: Path, image: str, command: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run the install command in the image: the only command with a network.

    The cache is the repository's, next to its issues' folders, so their runs
    reuse it and it needs no folder of the host's home. The image's own Python
    is never downloaded.
    """
    cache = repository.parent.parent / _UV_CACHE_DIRECTORY
    cache.mkdir(parents=True, exist_ok=True)
    variables = _sandbox_variables(repository) | {
        "UV_CACHE_DIR": str(cache),
        "UV_PYTHON_DOWNLOADS": "never",
    }
    arguments = _sandbox_command(
        image,
        command,
        variables,
        timeout=timeout,
        repository=repository,
        network=True,
        cache=cache,
    )
    return _podman_run(arguments, image, timeout)


def run_module(
    repository: Path, image: str, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a Python module in the image, with the clone's python when it has one.

    Only the folder is checked: the clone's `python` is a symlink to an
    interpreter of the image, so it does not resolve on the host.
    """
    environment = repository / ".venv" / "bin"
    python = environment / "python" if environment.is_dir() else "python"
    command = _sandbox_command(
        image,
        [str(python), "-m", *arguments],
        _sandbox_variables(repository),
        timeout=timeout,
        repository=repository,
    )
    return _podman_run(command, image, timeout)


def run_program(
    repository: Path, image: str, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a guideline command in the image, with the clone's tools first."""
    variables = _sandbox_variables(repository) | {"UV_FROZEN": "1"}
    command = _sandbox_command(
        image, arguments, variables, timeout=timeout, repository=repository
    )
    return _podman_run(command, image, timeout)


def has_xdist(repository: Path) -> bool:
    """Whether the clone's environment has pytest-xdist, as seen from the host.

    The clone's `python` links to an interpreter of the image, which the host
    lacks, and Wonka's own interpreter never runs the tests.
    """
    environment = repository / ".venv"
    return any(environment.glob("lib/python*/site-packages/xdist/__init__.py"))


def _podman_control(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a podman command that starts no container, such as a listing."""
    logger.debug("$ %s", shlex.join(arguments))
    return subprocess.run(  # noqa: S603
        arguments, text=True, capture_output=True, check=False
    )


def _listed_container(entry: object) -> tuple[str, str] | None:
    """Return a listed container's id and issue, or None when it lacks the label."""
    if not isinstance(entry, dict):
        return None
    labels = entry.get("Labels")
    if not isinstance(labels, dict) or not labels.get(ISSUE_LABEL):
        return None
    return str(entry.get("Id")), str(labels[ISSUE_LABEL])


def labelled_containers() -> list[tuple[str, str]]:
    """Return each container that carries Wonka's label, as `(id, issue)`.

    When podman cannot be asked, fails, or prints no listing, no container can
    be named, so none is returned.
    """
    arguments = [
        "podman",
        "ps",
        "-a",
        "--filter",
        f"label={ISSUE_LABEL}",
        "--format",
        "json",
    ]
    try:
        result = _podman_control(arguments)
    except OSError:
        logger.debug("leftover containers: podman is not available")
        return []
    if result.returncode:
        logger.debug("leftover containers: podman ps failed: %s", result.stderr.strip())
        return []
    try:
        listed = json.loads(result.stdout)
    except json.JSONDecodeError:
        logger.debug("leftover containers: podman ps printed no JSON listing")
        return []
    if not isinstance(listed, list):
        return []
    return [found for entry in listed if (found := _listed_container(entry))]


def _issue_folder(identity: str) -> Path | None:
    """Return the issue folder a label names, or None when it names none."""
    try:
        owner, repository, number = identity.split("/")
    except ValueError:
        return None
    if not number.isdigit():
        return None
    return workspace_root() / owner / repository / number


def _issue_in_use(identity: str) -> bool:
    """Whether the issue a label names is held by a process that still runs."""
    folder = _issue_folder(identity)
    return folder is not None and lock_held(folder)


def _remove_container(identifier: str) -> bool:
    """Remove one container; return whether podman did."""
    failure: str | None = None
    try:
        result = _podman_control(["podman", "rm", "-f", identifier])
        if result.returncode:
            failure = result.stderr.strip()
    except OSError as error:
        failure = str(error)
    if failure is not None:
        print(
            f"Could not remove the container {identifier}: {failure}",
            file=sys.stderr,
        )
        return False
    return True


def remove_leftover_containers() -> int:
    """Remove the labelled containers whose issue no running process holds.

    `--rm` only removes a container when podman stops it, so a killed run or a
    reboot leaves containers behind. One whose issue's `run.lock` names a
    process that still runs may be in use, so it stays.
    """
    removed = 0
    for identifier, identity in labelled_containers():
        if _issue_in_use(identity):
            continue
        if not _remove_container(identifier):
            continue
        print(f"Removed leftover container {identifier} of issue {identity}")
        removed += 1
    return removed

"""Running a cloned repository's own code: its tests, linter, and install.

Every process that executes code from a clone is started here, with an
environment that carries no credentials: on the host, or with `[sandbox]`
`image` set, in a disposable Podman container without a network.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from wonka.settings import sandbox_image

logger = logging.getLogger(__name__)
_SECRET_SUFFIXES = ("_KEY", "_KEY_ID", "_TOKEN", "_SECRET", "_PASSWORD")
# A forwarded SSH agent signs in as the user without any key in the environment.
_SECRET_NAMES = {"SSH_AUTH_SOCK"}
_ERROR_TAIL_CHARS = 2000
# pytest's exit code for a suite that has no tests yet.
_NO_TESTS_COLLECTED = 5
# What one container may use, so a runaway test cannot take the whole machine.
_SANDBOX_LIMITS = ("--memory=4g", "--cpus=2", "--pids-limit=512")
# The image's own folders; the host's PATH never reaches the container.
_SANDBOX_PATHS = ("/usr/local/bin", "/usr/bin", "/bin")
# The container's own HOME, a tmpfs inside it, never a folder of the host.
_SANDBOX_HOME = "/tmp"  # noqa: S108
# The uv cache of a clone, beside it and inside the workspace.
_UV_CACHE_DIRECTORY = ".uv-cache"
# Podman's own exit codes: a missing image, or a command the container could
# not start, which would otherwise read as the exit code of the code under test.
_PODMAN_ERROR_EXIT_CODES = (125, 126, 127)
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


def subprocess_environment() -> dict[str, str]:
    """Return the environment without credentials, for running repository code.

    Tests and build scripts of a cloned repository are untrusted, so they must
    not inherit the GitHub token or the model provider keys.
    """
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.endswith(_SECRET_SUFFIXES) and name not in _SECRET_NAMES
    }
    # Wonka's own virtual environment must not leak into the target's tools.
    environment.pop("VIRTUAL_ENV", None)
    # Keep bytecode caches out of clones whose .gitignore does not cover them.
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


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
    }


def _sandbox_command(
    image: str,
    command: list[str],
    variables: Mapping[str, str],
    *,
    repository: Path | None = None,
    network: bool = False,
    cache: Path | None = None,
) -> list[str]:
    """Return the whole podman command that runs one disposable container.

    The clone is mounted at its host path, writable, and its `.git` above that
    path again read-only, so the code under test cannot rewrite its history.
    """
    arguments = [
        "podman",
        "run",
        "--rm",
        "--init",
        "--read-only",
        "--userns=keep-id",
    ]
    if not network:
        arguments.append("--network=none")
    arguments += [*_SANDBOX_LIMITS, "--tmpfs", _SANDBOX_HOME]
    if repository is not None:
        arguments += ["--volume", f"{repository}:{repository}:rw"]
        arguments += [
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
    """Run podman, raising ValueError for podman's own failures.

    Podman inherits the host environment it needs for rootless storage; the
    container itself only gets the variables passed with `--env`.
    """
    try:
        result = subprocess.run(  # noqa: S603
            arguments,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as error:
        raise ValueError(
            "podman is required to run the repository's code in the [sandbox] "
            "image: install podman, or remove `image` from [sandbox]."
        ) from error
    if result.returncode in _PODMAN_ERROR_EXIT_CODES:
        detail = result.stderr[-_ERROR_TAIL_CHARS:].strip()
        problem = f": {detail}" if detail else ""
        raise ValueError(
            f"podman could not run the image {image!r}{problem}. Check that "
            "the image is present locally, such as with `make image-python`, "
            "and holds the tools the repository needs."
        )
    return result


def probe_sandbox(image: str) -> str:
    """Check that a container of the image runs and cannot reach the network.

    Returns what `wonka doctor` reports; raises ValueError when the image
    cannot be started or, worse, still reaches the network.
    """
    arguments = _sandbox_command(
        image,
        ["python", "-c", _PROBE_SCRIPT],
        _sandbox_variables(None),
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


def install_dependencies(repository: Path, timeout: int) -> None:
    """Run `uv sync --frozen` in a clone that has a lock file.

    It runs on every call, because a rebase may have brought new dependencies;
    an environment that is already up to date costs next to nothing. The lock
    file is installed as committed and never rewritten, so installing leaves
    no change in the clone.
    """
    if not (repository / "uv.lock").is_file():
        logger.debug("dependencies: nothing to install")
        return
    logger.info("dependencies: running uv sync in %s", repository)
    image = sandbox_image()
    if image is None:
        _sync_on_host(repository, timeout)
    else:
        _sync_in_sandbox(repository, image, timeout)


def _sync_on_host(repository: Path, timeout: int) -> None:
    """Run `uv sync --frozen` with the host's own uv."""
    try:
        result = subprocess.run(
            ["uv", "sync", "--frozen"],  # noqa: S607
            cwd=repository,
            env=subprocess_environment(),
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as error:
        raise ValueError(
            "uv is required to install the repository's dependencies."
        ) from error
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"uv sync did not finish within {timeout} seconds.") from error
    _check_sync(result)


def _sync_in_sandbox(repository: Path, image: str, timeout: int) -> None:
    """Run `uv sync --frozen` in the image: the only command with a network.

    The cache sits beside the clone, so it is reused by later runs and needs no
    folder of the host's home, and the image's own Python is never downloaded.
    """
    cache = repository.parent / _UV_CACHE_DIRECTORY
    cache.mkdir(parents=True, exist_ok=True)
    variables = _sandbox_variables(repository) | {
        "UV_CACHE_DIR": str(cache),
        "UV_PYTHON_DOWNLOADS": "never",
    }
    arguments = _sandbox_command(
        image,
        ["uv", "sync", "--frozen"],
        variables,
        repository=repository,
        network=True,
        cache=cache,
    )
    try:
        result = _podman_run(arguments, image, timeout)
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"uv sync did not finish within {timeout} seconds.") from error
    _check_sync(result)


def _check_sync(result: subprocess.CompletedProcess[str]) -> None:
    if result.returncode:
        raise ValueError(f"uv sync failed: {result.stderr[-_ERROR_TAIL_CHARS:]}")


def _clone_environment(repository: Path) -> Path | None:
    """Return the clone's own virtual environment, if it has one."""
    environment = repository / ".venv"
    return environment if (environment / "bin" / "python").is_file() else None


def run_module(
    repository: Path, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a Python module, such as pytest or Ruff, inside a clone.

    The clone's own virtual environment is used when it has one, otherwise the
    interpreter Wonka runs on, or the image's python in a sandbox.
    """
    image = sandbox_image()
    if image is not None:
        return _run_module_in_sandbox(repository, image, arguments, timeout)
    environment = _clone_environment(repository)
    python = environment / "bin" / "python" if environment else Path(sys.executable)
    # The arguments come from `tools._command`, which allows pytest and Ruff only.
    return subprocess.run(  # noqa: S603
        [str(python), "-m", *arguments],
        cwd=repository,
        env=subprocess_environment(),
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _run_module_in_sandbox(
    repository: Path, image: str, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a Python module in the image, with the clone's python when it has one.

    Only the folder of the clone's `python` is checked: the file itself is a
    symlink to an interpreter of the image, so resolving it here would point
    the container at a path of the host.
    """
    environment = repository / ".venv" / "bin"
    python = str(environment / "python") if environment.is_dir() else "python"
    command = _sandbox_command(
        image,
        [python, "-m", *arguments],
        _sandbox_variables(repository),
        repository=repository,
    )
    return _podman_run(command, image, timeout)


def run_program(
    repository: Path, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a command the clone's guidelines name, such as `make lint`, inside it.

    The clone's virtual environment comes first on PATH, so its tools are
    found, and uv installs its lock file as committed without rewriting it.
    """
    # The arguments come from `tools._guideline_command`, a guideline's own command.
    image = sandbox_image()
    if image is not None:
        return _run_program_in_sandbox(repository, image, arguments, timeout)
    variables = subprocess_environment()
    environment = _clone_environment(repository)
    if environment:
        variables["PATH"] = os.pathsep.join(
            [str(environment / "bin"), variables.get("PATH", "")]
        )
    variables["UV_FROZEN"] = "1"
    return subprocess.run(  # noqa: S603
        arguments,
        cwd=repository,
        env=variables,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _run_program_in_sandbox(
    repository: Path, image: str, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a guideline command in the image, with the clone's tools first."""
    variables = _sandbox_variables(repository)
    variables["UV_FROZEN"] = "1"
    command = _sandbox_command(image, arguments, variables, repository=repository)
    return _podman_run(command, image, timeout)


def has_xdist(repository: Path) -> bool:
    """Whether the environment that runs the clone's tests has pytest-xdist."""
    environment = _clone_environment(repository)
    if environment is None:
        return importlib.util.find_spec("xdist") is not None
    return any(environment.glob("lib/python*/site-packages/xdist/__init__.py"))


def run_pytest(repository: Path, timeout: int) -> subprocess.CompletedProcess[str]:
    """Run the clone's full pytest suite, on every CPU when pytest-xdist is there."""
    arguments = ["pytest", "-n", "auto"] if has_xdist(repository) else ["pytest"]
    logger.debug("tests: running %s in %s", " ".join(arguments), repository)
    return run_module(repository, arguments, timeout)


def check_baseline(repository: Path, timeout: int) -> None:
    """Fail when the clone's tests do not pass before anything was changed.

    Otherwise every round would be spent on failures the work did not cause.
    A suite that has no tests yet is accepted.
    """
    try:
        result = run_pytest(repository, timeout)
    except subprocess.TimeoutExpired as error:
        raise ValueError(
            f"The repository's tests did not finish within {timeout} seconds "
            "before any change. Raise command_timeout_seconds in [apply] of "
            "the config file."
        ) from error
    if result.returncode in (0, _NO_TESTS_COLLECTED):
        return
    output = f"{result.stdout}{result.stderr}"
    if "No module named pytest" in output:
        raise ValueError(
            "pytest is not installed for the repository. Wonka needs a uv "
            "project: a uv.lock whose environment includes pytest."
        )
    raise ValueError(
        "The repository's tests fail before any change, so nothing was "
        "implemented. Fix them on the default branch first.\n"
        f"{output[-_ERROR_TAIL_CHARS:]}"
    )

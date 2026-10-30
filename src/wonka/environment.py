"""Running a cloned repository's own code: its tests, linter, and install.

Every process that executes code from a clone is started here, with an
environment that carries no credentials: on the host, or with `[sandbox]`
`image` set, in a disposable Podman container without a network. Each one is
reported to the recorder that `recording` sets, so a run's log shows them all.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path

from wonka.redact import SECRET_SUFFIXES, log_tail
from wonka.settings import sandbox_image
from wonka.workspace import CodeStep

logger = logging.getLogger(__name__)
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
# The uv cache of a repository, shared by its issues inside the workspace.
_UV_CACHE_DIRECTORY = ".uv-cache"
_SYNC_COMMAND = ["uv", "sync", "--frozen"]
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


StepRecorder = Callable[[CodeStep], AbstractContextManager[None]]
_recorder: ContextVar[StepRecorder | None] = ContextVar("recorder", default=None)


@contextmanager
def recording(recorder: StepRecorder) -> Iterator[None]:
    """Report every process the block starts to `recorder`, which times it."""
    token = _recorder.set(recorder)
    try:
        yield
    finally:
        _recorder.reset(token)


def _recorded(
    step: str,
    command: list[str],
    image: str | None,
    run: Callable[[], subprocess.CompletedProcess[str]],
) -> subprocess.CompletedProcess[str]:
    """Run one step, reporting how it ended even when it raises."""
    entry: CodeStep = {
        "step": step,
        "command": command,
        "image": image,
        "exit_code": None,
        "timed_out": False,
        "output_tail": "",
    }
    recorder = _recorder.get()
    with recorder(entry) if recorder else nullcontext():
        try:
            result = run()
        except subprocess.TimeoutExpired:
            entry["timed_out"] = True
            raise
        except Exception as error:
            entry["error"] = log_tail(str(error))
            raise
        entry["exit_code"] = result.returncode
        if result.returncode:
            entry["output_tail"] = log_tail(f"{result.stdout}{result.stderr}")
    return result


def subprocess_environment() -> dict[str, str]:
    """Return the environment without credentials, for running repository code.

    Tests and build scripts of a cloned repository are untrusted, so they must
    not inherit the GitHub token or the model provider keys.
    """
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.endswith(SECRET_SUFFIXES) and name not in _SECRET_NAMES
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
    arguments += [
        *_SANDBOX_LIMITS,
        "--http-proxy=false",
        f"--timeout={timeout}",
        "--tmpfs",
        _SANDBOX_HOME,
    ]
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


def probe_sandbox(image: str) -> str:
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
    try:
        result = _recorded(
            "install",
            _SYNC_COMMAND,
            image,
            lambda: (
                _sync_on_host(repository, timeout)
                if image is None
                else _sync_in_sandbox(repository, image, timeout)
            ),
        )
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"uv sync did not finish within {timeout} seconds.") from error
    if result.returncode:
        raise ValueError(f"uv sync failed: {result.stderr[-_ERROR_TAIL_CHARS:]}")


def _sync_on_host(repository: Path, timeout: int) -> subprocess.CompletedProcess[str]:
    """Run `uv sync --frozen` with the host's own uv."""
    try:
        # uv is looked up on PATH like every tool Wonka runs.
        return subprocess.run(  # noqa: S603
            _SYNC_COMMAND,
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


def _sync_in_sandbox(
    repository: Path, image: str, timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run `uv sync --frozen` in the image: the only command with a network.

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
        _SYNC_COMMAND,
        variables,
        timeout=timeout,
        repository=repository,
        network=True,
        cache=cache,
    )
    return _podman_run(arguments, image, timeout)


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
    return _recorded(
        "module",
        arguments,
        image,
        lambda: (
            _run_module_on_host(repository, arguments, timeout)
            if image is None
            else _run_module_in_sandbox(repository, image, arguments, timeout)
        ),
    )


def _run_module_on_host(
    repository: Path, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a Python module with the clone's python, or the one Wonka runs on."""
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
        timeout=timeout,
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
    image = sandbox_image()
    return _recorded(
        "program",
        arguments,
        image,
        lambda: (
            _run_program_on_host(repository, arguments, timeout)
            if image is None
            else _run_program_in_sandbox(repository, image, arguments, timeout)
        ),
    )


def _run_program_on_host(
    repository: Path, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a guideline command with the clone's tools first on PATH."""
    variables = subprocess_environment()
    environment = _clone_environment(repository)
    if environment:
        variables["PATH"] = os.pathsep.join(
            [str(environment / "bin"), variables.get("PATH", "")]
        )
    variables["UV_FROZEN"] = "1"
    # The arguments come from `tools._guideline_command`, a guideline's own command.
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
    command = _sandbox_command(
        image, arguments, variables, timeout=timeout, repository=repository
    )
    return _podman_run(command, image, timeout)


def has_xdist(repository: Path) -> bool:
    """Whether the environment that runs the clone's tests has pytest-xdist.

    In a sandbox the clone's `python` links to an interpreter of the image, which
    the host lacks, and Wonka's own interpreter never runs the tests.
    """
    if sandbox_image() is None:
        environment = _clone_environment(repository)
    else:
        environment = repository / ".venv"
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

"""Running a cloned repository's own code: its tests, linter, and install.

Every process that executes code from a clone goes through here, with an
environment that carries no credentials: on the host, or with `[sandbox]`
`image` set, in a container of `wonka.sandbox`. Each one is reported to the
recorder that `recording` sets, so a run's log shows them all.
"""

from __future__ import annotations

import importlib.util
import logging
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from functools import partial
from pathlib import Path

from wonka import sandbox
from wonka.redact import SECRET_SUFFIXES, log_tail
from wonka.settings import sandbox_image
from wonka.workspace import CodeStep

logger = logging.getLogger(__name__)
# A forwarded SSH agent signs in as the user without any key in the environment.
_SECRET_NAMES = {"SSH_AUTH_SOCK"}
_ERROR_TAIL_CHARS = 2000
# pytest's exit code for a suite that has no tests yet.
_NO_TESTS_COLLECTED = 5
_SYNC_COMMAND = ["uv", "sync", "--frozen"]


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


def _on_host(
    repository: Path, command: list[str], variables: dict[str, str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a command of a clone on this machine, with the given environment."""
    # uv and the guidelines' tools are looked up on PATH like every tool Wonka runs.
    return subprocess.run(  # noqa: S603
        command,
        cwd=repository,
        env=variables,
        text=True,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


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
        run = partial(
            _on_host, repository, _SYNC_COMMAND, subprocess_environment(), timeout
        )
    else:
        run = partial(sandbox.sync, repository, image, _SYNC_COMMAND, timeout)
    try:
        result = _recorded("install", _SYNC_COMMAND, image, run)
    except FileNotFoundError as error:
        raise ValueError(
            "uv is required to install the repository's dependencies."
        ) from error
    except subprocess.TimeoutExpired as error:
        raise ValueError(f"uv sync did not finish within {timeout} seconds.") from error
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
    # The arguments come from `tools._command`, which allows pytest and Ruff only.
    if image is None:
        environment = _clone_environment(repository)
        python = environment / "bin" / "python" if environment else sys.executable
        run = partial(
            _on_host,
            repository,
            [str(python), "-m", *arguments],
            subprocess_environment(),
            timeout,
        )
    else:
        run = partial(sandbox.run_module, repository, image, arguments, timeout)
    return _recorded("module", arguments, image, run)


def run_program(
    repository: Path, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a command the clone's guidelines name, such as `make lint`, inside it.

    The clone's virtual environment comes first on PATH, so its tools are
    found, and uv installs its lock file as committed without rewriting it.
    """
    image = sandbox_image()
    # The arguments come from `tools._guideline_command`, a guideline's own command.
    if image is None:
        variables = subprocess_environment()
        environment = _clone_environment(repository)
        if environment:
            variables["PATH"] = os.pathsep.join(
                [str(environment / "bin"), variables.get("PATH", "")]
            )
        variables["UV_FROZEN"] = "1"
        run = partial(_on_host, repository, arguments, variables, timeout)
    else:
        run = partial(sandbox.run_program, repository, image, arguments, timeout)
    return _recorded("program", arguments, image, run)


def open_sandbox(
    repository: Path, command: list[str], *, install: bool, write: bool, timeout: int
) -> int:
    """Run a person's command in the clone's container; return its exit code.

    Only the sandbox opens one, never this machine, and nothing records it: it
    runs on the terminal, so Wonka never sees its output.
    """
    image = sandbox_image()
    if image is None:
        raise ValueError("Set [sandbox] image in the config file to open a sandbox.")
    return sandbox.attach(
        repository, image, command, install=install, write=write, timeout=timeout
    )


def has_xdist(repository: Path) -> bool:
    """Whether the environment that runs the clone's tests has pytest-xdist."""
    if sandbox_image() is not None:
        return sandbox.has_xdist(repository)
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

"""Running a cloned repository's own code: its tests, linter, and install.

Every process that executes code from a clone is started here, with an
environment that carries no credentials.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger(__name__)
_SECRET_SUFFIXES = ("_KEY", "_KEY_ID", "_TOKEN", "_SECRET", "_PASSWORD")
# A forwarded SSH agent signs in as the user without any key in the environment.
_SECRET_NAMES = {"SSH_AUTH_SOCK"}
_ERROR_TAIL_CHARS = 2000
# pytest's exit code for a suite that has no tests yet.
_NO_TESTS_COLLECTED = 5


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
    logger.debug("dependencies: running uv sync in %s", repository)
    try:
        # uv is looked up on PATH like every tool Wonka runs.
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
    if result.returncode:
        raise ValueError(f"uv sync failed: {result.stderr[-_ERROR_TAIL_CHARS:]}")


def run_module(
    repository: Path, arguments: list[str], timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run a Python module, such as pytest or Ruff, inside a clone.

    The clone's own virtual environment is used when it has one, otherwise the
    interpreter Wonka runs on.
    """
    target_python = repository / ".venv" / "bin" / "python"
    python = target_python if target_python.is_file() else Path(sys.executable)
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


def run_pytest(repository: Path, timeout: int) -> subprocess.CompletedProcess[str]:
    """Run the clone's full pytest suite."""
    logger.debug("tests: running pytest in %s", repository)
    return run_module(repository, ["pytest"], timeout)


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
            "before any change. Raise command_timeout_seconds in [implement] of "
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

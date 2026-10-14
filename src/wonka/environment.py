"""Environment for the processes that run a cloned repository's code."""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)
_SECRET_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET", "_PASSWORD")
_ERROR_TAIL_CHARS = 2000


def subprocess_environment() -> dict[str, str]:
    """Return the environment without credentials, for running repository code.

    Tests and build scripts of a cloned repository are untrusted, so they must
    not inherit the GitHub token or the model provider keys.
    """
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.endswith(_SECRET_SUFFIXES)
    }
    # Wonka's own virtual environment must not leak into the target's tools.
    environment.pop("VIRTUAL_ENV", None)
    # Keep bytecode caches out of clones whose .gitignore does not cover them.
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    return environment


def install_dependencies(repository: Path, timeout: int) -> bool:
    """Run `uv sync` in a clone that has a lock file but no environment yet.

    Returns whether dependencies were installed.
    """
    if not (repository / "uv.lock").is_file() or (repository / ".venv").exists():
        logger.debug("dependencies: nothing to install")
        return False
    logger.debug("dependencies: running uv sync in %s", repository)
    try:
        result = subprocess.run(
            ["uv", "sync"],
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
    return True

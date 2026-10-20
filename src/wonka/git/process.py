"""Subprocess runner shared by the git and GitHub wrappers."""

from __future__ import annotations

import logging
import os
import shlex
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)
_MAX_LOGGED_ARGUMENT_CHARS = 80


class GitError(Exception):
    """A git or GitHub CLI command failed."""


def execute(
    arguments: list[str],
    *,
    timeout: int,
    cwd: Path | None = None,
    environment: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command without a shell or prompts and return its result.

    `environment` adds variables to the ones the command inherits.
    """
    logger.debug(
        "$ %s",
        shlex.join(argument[:_MAX_LOGGED_ARGUMENT_CHARS] for argument in arguments),
    )
    try:
        # An argument list, never a shell, so nothing in it is interpreted.
        return subprocess.run(  # noqa: S603
            arguments,
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
            env={
                **os.environ,
                "GIT_TERMINAL_PROMPT": "0",
                "GH_PROMPT_DISABLED": "1",
                **(environment or {}),
            },
        )
    except FileNotFoundError as error:
        raise GitError(f"{arguments[0]} is not installed or not on PATH.") from error
    except subprocess.TimeoutExpired as error:
        raise GitError(
            f"{arguments[0]} did not finish within {timeout} seconds."
        ) from error


def run(
    arguments: list[str],
    *,
    timeout: int,
    cwd: Path | None = None,
    environment: dict[str, str] | None = None,
) -> str:
    """Run a command and return its standard output, raising when it fails."""
    result = execute(arguments, timeout=timeout, cwd=cwd, environment=environment)
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise GitError(f"{arguments[0]} failed: {detail}")
    return result.stdout

"""Subprocess runner shared by the git and GitHub wrappers."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


class GitError(Exception):
    """A git or GitHub CLI command failed."""


def execute(
    arguments: list[str], *, timeout: int, cwd: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a command without a shell or prompts and return its result."""
    try:
        return subprocess.run(
            arguments,
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GH_PROMPT_DISABLED": "1"},
        )
    except FileNotFoundError as error:
        raise GitError(f"{arguments[0]} is not installed or not on PATH.") from error
    except subprocess.TimeoutExpired as error:
        raise GitError(
            f"{arguments[0]} did not finish within {timeout} seconds."
        ) from error


def run(arguments: list[str], *, timeout: int, cwd: Path | None = None) -> str:
    """Run a command and return its standard output, raising when it fails."""
    result = execute(arguments, timeout=timeout, cwd=cwd)
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise GitError(f"{arguments[0]} failed: {detail}")
    return result.stdout

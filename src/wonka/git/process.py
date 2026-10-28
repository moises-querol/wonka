"""Subprocess runner shared by the git and GitHub wrappers."""

from __future__ import annotations

import logging
import os
import shlex
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)
_MAX_LOGGED_ARGUMENT_CHARS = 80
# Authenticate network operations through gh for one process only. Credentials
# stay in its environment and are never written to a clone or command argument.
CREDENTIALS = [
    "-c",
    "credential.helper=",
    "-c",
    "credential.helper=!gh auth git-credential",
]


class GitError(Exception):
    """A git or GitHub CLI command failed."""


def execute(
    arguments: list[str],
    *,
    timeout: int,
    cwd: Path | None = None,
    environment: dict[str, str] | None = None,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a command without a shell or prompts and return its result.

    `environment` adds variables to the ones the command inherits, and
    `stdin` is the command's input.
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
            input=stdin,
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


def attached(arguments: list[str]) -> int:
    """Run an interactive command on the terminal and return its exit code.

    Unlike `execute`, the command shares the terminal and may prompt, as
    `gh auth login` must.
    """
    logger.debug("$ %s", shlex.join(arguments))
    try:
        return subprocess.run(arguments, check=False).returncode  # noqa: S603
    except FileNotFoundError as error:
        raise GitError(f"{arguments[0]} is not installed or not on PATH.") from error


def run(
    arguments: list[str],
    *,
    timeout: int,
    cwd: Path | None = None,
    environment: dict[str, str] | None = None,
    stdin: str | None = None,
) -> str:
    """Run a command and return its standard output, raising when it fails."""
    result = execute(
        arguments, timeout=timeout, cwd=cwd, environment=environment, stdin=stdin
    )
    if result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise GitError(f"{arguments[0]} failed: {detail}")
    return result.stdout


def remote_has_branch(
    url: str,
    branch: str,
    *,
    timeout: int = 60,
    environment: dict[str, str] | None = None,
) -> bool:
    """Return whether a reachable remote has a branch, without cloning it."""
    output = run(
        ["git", *CREDENTIALS, "ls-remote", "--heads", url, f"refs/heads/{branch}"],
        timeout=timeout,
        environment=environment,
    )
    return bool(output.strip())


def default_branch(
    url: str, *, timeout: int = 60, environment: dict[str, str] | None = None
) -> str:
    """Return a reachable remote's default branch without cloning it."""
    output = run(
        ["git", *CREDENTIALS, "ls-remote", "--symref", url, "HEAD"],
        timeout=timeout,
        environment=environment,
    )
    for line in output.splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[0] == "ref:" and fields[2] == "HEAD":
            return fields[1].removeprefix("refs/heads/")
    raise GitError("git ls-remote returned no default branch (HEAD symref).")

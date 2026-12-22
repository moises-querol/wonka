"""Subprocess runner shared by the git and GitHub wrappers."""

from __future__ import annotations

import logging
import os
import re
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path
from time import sleep

from wonka.retry import RETRIES, backoff, rate_limit_backoff

logger = logging.getLogger(__name__)
_MAX_LOGGED_ARGUMENT_CHARS = 80
_REMOTE_TIMEOUT = 60
# Authenticate git through gh for one process only, including the downloads a
# partial clone makes on demand during local commands. The helper is set in the
# environment, so neither it nor a token is written to a clone or an argument.
CREDENTIALS = {
    "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "credential.helper",
    "GIT_CONFIG_VALUE_0": "",
    "GIT_CONFIG_KEY_1": "credential.helper",
    "GIT_CONFIG_VALUE_1": "!gh auth git-credential",
}
# Leave out the host's own git configuration. A `url.<base>.insteadOf` there
# would send pushes over the user's SSH key instead of the account's token, and
# settings such as `commit.gpgsign` would sign Wonka's commits as the user.
ISOLATED = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
_RATE_LIMITED = re.compile(
    r"rate limit|abuse detection|\bHTTP 429\b|returned error: 429", re.IGNORECASE
)
# The request never reached GitHub, so nothing can have happened.
_NOT_SENT = re.compile(
    r"could not resolve|no such host|name resolution|connection refused"
    r"|failed to connect|network is unreachable|dial tcp|tls handshake",
    re.IGNORECASE,
)
# `gh` puts the status in parentheses only after a message from GitHub.
_SERVER_ERROR = re.compile(r"(?:\bHTTP|returned error:) (5\d\d)\b", re.IGNORECASE)
# The request may have been carried out, but the answer never came.
_NO_ANSWER = re.compile(
    r"did not finish within|connection reset|timed out|timeout|\bEOF\b"
    r"|remote end hung up|unexpected disconnect|rpc failed|empty reply"
    rf"|{_SERVER_ERROR.pattern}|gnutls|\bssl\b",
    re.IGNORECASE,
)


class GitError(Exception):
    """A git or GitHub CLI command failed."""


class NotFoundError(GitError):
    """GitHub answered 404: what the request names does not exist, or is hidden."""


class UnavailableError(GitError):
    """GitHub kept failing or giving no answer until the retries were spent."""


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
    `stdin` is the command's input. The command never reads the host's global
    or system git configuration.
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
                **ISOLATED,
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


def is_passing(error: GitError) -> bool:
    """Whether a failure comes from the network or GitHub, not from the request."""
    return any(
        pattern.search(str(error)) for pattern in (_RATE_LIMITED, _NOT_SENT, _NO_ANSWER)
    )


def _retry_delay(retry: int, failure: str, repeatable: bool) -> float | None:
    """Return the wait before a retry, or None when one could not help."""
    if _RATE_LIMITED.search(failure):
        return rate_limit_backoff(retry)
    if _NOT_SENT.search(failure) or (repeatable and _NO_ANSWER.search(failure)):
        return backoff(retry)
    return None


def retried(call: Callable[[], str], *, repeatable: bool = True) -> str:
    """Return what a call to GitHub or a remote answers, retrying passing failures.

    `repeatable` says that doing the request twice does no harm. Otherwise it
    is retried only when GitHub certainly did not carry it out: a rate limit,
    or a connection that never opened. A server or network failure that
    outlasts the retries is raised as an `UnavailableError`.
    """
    for retry in range(1, RETRIES + 1):
        try:
            return call()
        except GitError as error:
            delay = _retry_delay(retry, str(error), repeatable)
            if delay is None:
                raise
            logger.debug("%s; retry %d of %d in %ds", error, retry, RETRIES, delay)
            sleep(delay)
    try:
        return call()
    except GitError as error:
        text = str(error)
        if _RATE_LIMITED.search(text) or not is_passing(error):
            raise
        if status := _SERVER_ERROR.search(text):
            text = (
                f"GitHub still answers with a server error (HTTP {status[1]}) after "
                f"{RETRIES + 1} tries. The problem is on GitHub's side and usually "
                "passes on its own."
            )
        raise UnavailableError(text) from error


def remote_has_branch(
    url: str, branch: str, *, environment: dict[str, str] | None = None
) -> bool:
    """Return whether a reachable remote has a branch, without cloning it."""
    output = retried(
        lambda: run(
            ["git", "ls-remote", "--heads", url, f"refs/heads/{branch}"],
            timeout=_REMOTE_TIMEOUT,
            environment={**CREDENTIALS, **(environment or {})},
        )
    )
    return bool(output.strip())


def default_branch(url: str, *, environment: dict[str, str] | None = None) -> str:
    """Return a reachable remote's default branch without cloning it."""
    output = retried(
        lambda: run(
            ["git", "ls-remote", "--symref", url, "HEAD"],
            timeout=_REMOTE_TIMEOUT,
            environment={**CREDENTIALS, **(environment or {})},
        )
    )
    for line in output.splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[0] == "ref:" and fields[2] == "HEAD":
            return fields[1].removeprefix("refs/heads/")
    raise GitError("git ls-remote returned no default branch (HEAD symref).")

"""Repository-scoped tools for the agents."""

from __future__ import annotations

import functools
import shlex
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

from langchain.tools import tool

from wonka.environment import subprocess_environment
from wonka.git import GitError, Repository

EXCLUDED_PARTS = {
    ".git",
    ".venv",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    "node_modules",
}
EXCLUDED_NAMES = {".env"}
WORKFLOWS = (".github", "workflows")
# Ruff flags an agent may pass. Anything else that starts with a dash is refused,
# because several Ruff options read or write a path of the caller's choosing.
RUFF_FLAGS = {
    "check": {"--fix", "--diff", "--statistics"},
    "format": {"--check", "--diff"},
}


def _is_excluded(relative: Path) -> bool:
    return (
        any(part in EXCLUDED_PARTS for part in relative.parts)
        or relative.name in EXCLUDED_NAMES
        or relative.name.startswith(".env.")
    )


def _inside_repository(repository: Path, path: str) -> Path:
    candidate = (repository / path).resolve()
    try:
        relative = candidate.relative_to(repository)
    except ValueError as error:
        raise ValueError("Path must stay within the repository.") from error
    if _is_excluded(relative):
        raise ValueError("Path is excluded from agent access.")
    return candidate


def _writable(repository: Path, path: str) -> Path:
    target = _inside_repository(repository, path)
    if target.relative_to(repository).parts[:2] == WORKFLOWS:
        raise ValueError("Workflow files cannot be changed.")
    return target


def _ruff_arguments(arguments: list[str], repository: Path) -> list[str]:
    """Accept `check` or `format` with known flags and paths inside the repository."""
    if arguments[:1] not in (["check"], ["format"]):
        raise ValueError("Only `ruff check` and `ruff format` are permitted.")
    allowed = RUFF_FLAGS[arguments[0]]
    for argument in arguments[1:]:
        if argument.startswith("-"):
            if argument not in allowed:
                raise ValueError(f"Ruff option {argument} is not permitted.")
        else:
            _inside_repository(repository, argument)
    return arguments


def _command(command: str, repository: Path) -> list[str]:
    """Turn an agent's command into the pytest or Ruff process to run.

    The program always runs as a module of the repository's own interpreter, so
    `uv` and `python` prefixes are dropped rather than executed.
    """
    arguments = shlex.split(command)
    if arguments[:2] in (["uv", "run"], ["python", "-m"]):
        arguments = arguments[2:]
    if arguments[:1] == ["pytest"]:
        module_arguments = arguments
    elif arguments[:1] == ["ruff"]:
        module_arguments = ["ruff", *_ruff_arguments(arguments[1:], repository)]
    else:
        raise ValueError("Only pytest and ruff commands are permitted.")
    target_python = repository / ".venv" / "bin" / "python"
    python = target_python if target_python.is_file() else Path(sys.executable)
    return [str(python), "-m", *module_arguments]


def run_pytest(
    repository: Path, command_timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run the target repository's full pytest suite."""
    return subprocess.run(
        _command("pytest", repository),
        cwd=repository,
        env=subprocess_environment(),
        text=True,
        capture_output=True,
        timeout=command_timeout,
        check=False,
    )


def _agent_tool(function: Callable[..., str]) -> Callable[..., str]:
    """Make a tool that tells the agent about a refused or failed call.

    Without this, one wrong path from the model would end the whole run.
    """

    @functools.wraps(function)
    def reporting(*args: object, **kwargs: object) -> str:
        try:
            return function(*args, **kwargs)
        except (ValueError, OSError, GitError) as error:
            return f"Error: {error}"

    return tool(reporting)


def reading_tools(repository: Path) -> list[Callable[..., str]]:
    """Return the tools that inspect a repository without changing it."""

    @_agent_tool
    def list_files(path: str = ".") -> str:
        """List the files below a repository path, leaving out ignored ones."""
        target = _inside_repository(repository, path)
        if not target.is_dir():
            raise ValueError("Path is not a directory.")
        below = target.relative_to(repository)
        return "\n".join(
            name.as_posix()
            for name in Repository(repository).files()
            if name.is_relative_to(below) and not _is_excluded(name)
        )

    @_agent_tool
    def read_file(path: str) -> str:
        """Read a UTF-8 text file within the repository."""
        target = _inside_repository(repository, path)
        if not target.is_file():
            raise ValueError("Path is not a file.")
        return target.read_text(encoding="utf-8")

    return [list_files, read_file]


def repository_tools(
    repository: Path, command_timeout: int
) -> list[Callable[..., str]]:
    """Return the tools that inspect, change, and check a repository."""

    @_agent_tool
    def write_file(path: str, content: str) -> str:
        """Create a UTF-8 text file, or replace all of an existing one."""
        target = _writable(repository, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {target.relative_to(repository)}"

    @_agent_tool
    def edit_file(path: str, old_text: str, new_text: str) -> str:
        """Replace one piece of text in a file; `old_text` must occur exactly once."""
        target = _writable(repository, path)
        if not target.is_file():
            raise ValueError("Path is not a file.")
        text = target.read_text(encoding="utf-8")
        count = text.count(old_text) if old_text else 0
        if count != 1:
            raise ValueError(
                f"old_text occurs {count} times in the file; it must occur exactly "
                "once. Copy it from the file, with enough lines to be unique."
            )
        target.write_text(text.replace(old_text, new_text), encoding="utf-8")
        return f"Edited {target.relative_to(repository)}"

    @_agent_tool
    def run_command(command: str) -> str:
        """Run a pytest or ruff command in the repository and return its output."""
        try:
            result = subprocess.run(
                _command(command, repository),
                cwd=repository,
                env=subprocess_environment(),
                text=True,
                capture_output=True,
                timeout=command_timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return f"The command did not finish within {command_timeout} seconds."
        return (
            f"exit code: {result.returncode}\n"
            f"stdout:\n{result.stdout}\n"
            f"stderr:\n{result.stderr}"
        )

    return [*reading_tools(repository), write_file, edit_file, run_command]

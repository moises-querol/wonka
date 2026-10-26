"""Repository-scoped tools for the agents."""

from __future__ import annotations

import ast
import functools
import platform
import re
import shlex
import subprocess
from collections.abc import Callable
from pathlib import Path

from langchain.tools import BaseTool, tool

from wonka.environment import run_module, run_program
from wonka.git import GitError, Repository
from wonka.guidelines import guideline_commands, normalized_command

EXCLUDED_PARTS = {
    ".git",
    ".venv",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    "node_modules",
}
EXCLUDED_NAMES = {".env"}
# Templates of an `.env` file name variables without holding their values, and
# changes that add a setting keep them up to date; other `.env.*` files are
# excluded.
ENV_TEMPLATES = {".env.example", ".env.sample", ".env.template"}
WORKFLOWS = (".github", "workflows")
# Ruff flags an agent may pass. Anything else that starts with a dash is refused,
# because several Ruff options read or write a path of the caller's choosing.
RUFF_FLAGS = {
    "check": {"--fix", "--diff", "--statistics"},
    "format": {"--check", "--diff"},
}
# Programs a guideline command may not start: Wonka runs every Git and GitHub
# operation itself.
RESERVED_PROGRAMS = {"git", "gh"}
# Limits on what one tool call returns, so a large file, a long listing, or a
# verbose test run cannot fill the agent's context.
MAX_OUTPUT_CHARS = 20_000
MAX_LISTED_FILES = 500
MAX_MATCHES = 100
MAX_MATCH_CHARS = 200


def _is_excluded(relative: Path) -> bool:
    return (
        any(part in EXCLUDED_PARTS for part in relative.parts)
        or relative.name in EXCLUDED_NAMES
        or (relative.name.startswith(".env.") and relative.name not in ENV_TEMPLATES)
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


def _unparsable(target: Path, text: str) -> str:
    """Say when a Python file no longer parses, so the agent fixes it at once.

    An agent that runs out of steps right after such an edit would otherwise
    leave the round's tests failing on it. The file is parsed, never run.
    """
    if target.suffix != ".py":
        return ""
    try:
        ast.parse(text, filename=target.name)
    except SyntaxError as error:
        return (
            f", but Python {platform.python_version()} cannot parse it: line "
            f"{error.lineno}: {error.msg}. Fix it before you finish."
        )
    return ""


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
    """Turn an agent's command into the pytest or Ruff module call to run.

    The program always runs as a module of the repository's own interpreter, so
    `uv` and `python` prefixes are dropped rather than executed.
    """
    arguments = shlex.split(command)
    if arguments[:2] in (["uv", "run"], ["python", "-m"]):
        arguments = arguments[2:]
    if arguments[:1] == ["pytest"]:
        return arguments
    if arguments[:1] == ["ruff"]:
        return ["ruff", *_ruff_arguments(arguments[1:], repository)]
    raise ValueError(
        "Only pytest, ruff, and commands written in the repository's guidelines "
        "are permitted."
    )


def _guideline_command(command: str, commands: frozenset[str]) -> list[str] | None:
    """Return the arguments of a command the guidelines name, or None for another."""
    if normalized_command(command) not in commands:
        return None
    arguments = shlex.split(command)
    if arguments[0] in RESERVED_PROGRAMS:
        raise ValueError("Git and GitHub commands are run by Wonka, not by agents.")
    return arguments


def _files(repository: Path, target: Path) -> list[Path]:
    """Return the files at or below a path that an agent may see."""
    below = target.relative_to(repository)
    return [
        name
        for name in Repository(repository).files()
        if name.is_relative_to(below) and not _is_excluded(name)
    ]


def _lines_from(text: str, start_line: int) -> str:
    """Return a file's text from a line on, cut at a line end when too long."""
    lines = text.splitlines(keepends=True)
    if start_line < 1 or start_line > max(len(lines), 1):
        raise ValueError(f"start_line must be between 1 and {max(len(lines), 1)}.")
    kept: list[str] = []
    size = 0
    for line in lines[start_line - 1 :]:
        if kept and size + len(line) > MAX_OUTPUT_CHARS:
            break
        kept.append(line[:MAX_OUTPUT_CHARS])
        size += len(line)
    last = start_line + len(kept) - 1
    if last >= len(lines):
        return "".join(kept)
    return (
        f"{''.join(kept)}\n[Cut after line {last} of {len(lines)}. Call read_file "
        f"with start_line={last + 1} for what follows.]"
    )


def _tail(text: str) -> str:
    """Keep the end of a command's output, where its failures are reported."""
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    omitted = len(text) - MAX_OUTPUT_CHARS
    return (
        f"[The first {omitted} characters were left out.]\n{text[-MAX_OUTPUT_CHARS:]}"
    )


def _agent_tool(function: Callable[..., str]) -> BaseTool:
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


def reading_tools(repository: Path) -> list[BaseTool]:
    """Return the tools that inspect a repository without changing it."""

    @_agent_tool
    def list_files(path: str = ".") -> str:
        """List the files below a repository path, leaving out ignored ones."""
        target = _inside_repository(repository, path)
        if not target.is_dir():
            raise ValueError("Path is not a directory.")
        names = [name.as_posix() for name in _files(repository, target)]
        listing = "\n".join(names[:MAX_LISTED_FILES])
        if len(names) <= MAX_LISTED_FILES:
            return listing
        return (
            f"{listing}\n[{len(names) - MAX_LISTED_FILES} more files are not "
            "shown. List a folder below this one to see its files.]"
        )

    @_agent_tool
    def read_file(path: str, start_line: int = 1) -> str:
        """Read a UTF-8 text file within the repository, from a line on.

        A long file is cut at a line end, with a note that says where to
        continue.
        """
        target = _inside_repository(repository, path)
        if not target.is_file():
            raise ValueError("Path is not a file.")
        return _lines_from(target.read_text(encoding="utf-8"), start_line)

    @_agent_tool
    def search_files(pattern: str, path: str = ".") -> str:
        """Find the lines that match a regular expression below a repository path.

        Returns one `path:line: text` per match.
        """
        try:
            expression = re.compile(pattern)
        except re.error as error:
            raise ValueError(f"Not a regular expression: {error}") from error
        matches: list[str] = []
        for name in _files(repository, _inside_repository(repository, path)):
            try:
                text = _inside_repository(repository, str(name)).read_text("utf-8")
            except (ValueError, OSError):
                # Not text, or a link that leaves the repository.
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                if not expression.search(line):
                    continue
                if len(matches) == MAX_MATCHES:
                    return "\n".join(
                        [*matches, "[More matches are not shown. Narrow the search.]"]
                    )
                matches.append(f"{name.as_posix()}:{number}: {line[:MAX_MATCH_CHARS]}")
        return "\n".join(matches) or "No matches."

    return [list_files, read_file, search_files]


def repository_tools(repository: Path, command_timeout: int) -> list[BaseTool]:
    """Return the tools that inspect, change, and check a repository.

    The guidelines' commands are read now, so an edit to the guidelines cannot
    permit a command for the agent that made it.
    """
    commands = guideline_commands(Repository(repository))

    @_agent_tool
    def write_file(path: str, content: str) -> str:
        """Create a UTF-8 text file, or replace all of an existing one."""
        target = _writable(repository, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {target.relative_to(repository)}{_unparsable(target, content)}"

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
        edited = text.replace(old_text, new_text)
        target.write_text(edited, encoding="utf-8")
        return f"Edited {target.relative_to(repository)}{_unparsable(target, edited)}"

    @_agent_tool
    def move_file(source: str, destination: str) -> str:
        """Move or rename a file; the destination must not exist yet."""
        origin = _writable(repository, source)
        target = _writable(repository, destination)
        if not origin.is_file():
            raise ValueError("Source is not a file.")
        if target.exists():
            raise ValueError("Destination already exists.")
        target.parent.mkdir(parents=True, exist_ok=True)
        origin.rename(target)
        return (
            f"Moved {origin.relative_to(repository)} to "
            f"{target.relative_to(repository)}"
        )

    @_agent_tool
    def delete_file(path: str) -> str:
        """Delete a file from the repository."""
        target = _writable(repository, path)
        if not target.is_file():
            raise ValueError("Path is not a file.")
        target.unlink()
        return f"Deleted {target.relative_to(repository)}"

    @_agent_tool
    def run_command(command: str) -> str:
        """Run pytest, ruff, or a command the repository's guidelines name.

        A guideline command must be written as the guidelines write it. Returns
        its output; long output is cut to its end.
        """
        arguments = _guideline_command(command, commands)
        try:
            if arguments is None:
                result = run_module(
                    repository, _command(command, repository), command_timeout
                )
            else:
                result = run_program(repository, arguments, command_timeout)
        except subprocess.TimeoutExpired:
            return f"The command did not finish within {command_timeout} seconds."
        return (
            f"exit code: {result.returncode}\n"
            f"stdout:\n{_tail(result.stdout)}\n"
            f"stderr:\n{_tail(result.stderr)}"
        )

    return [
        *reading_tools(repository),
        write_file,
        edit_file,
        move_file,
        delete_file,
        run_command,
    ]

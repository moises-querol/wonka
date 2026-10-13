"""Repository-scoped tools for the planning and implementation agents."""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

from langchain.tools import tool

from wonka.environment import subprocess_environment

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


def _is_included(path: Path, repository: Path) -> bool:
    relative = path.relative_to(repository)
    return (
        not any(part in EXCLUDED_PARTS for part in relative.parts)
        and path.name not in EXCLUDED_NAMES
        and not path.name.startswith(".env.")
    )


def _walk(root: Path, repository: Path) -> Iterator[Path]:
    """Yield included paths below root in sorted order, pruning excluded folders."""
    for current, directories, names in os.walk(root):
        directories[:] = sorted(
            name
            for name in directories
            if _is_included(Path(current, name), repository)
        )
        for name in sorted([*directories, *names]):
            path = Path(current, name)
            if _is_included(path, repository):
                yield path


def _inside_repository(repository: Path, path: str) -> Path:
    candidate = (repository / path).resolve()
    try:
        candidate.relative_to(repository)
    except ValueError as error:
        raise ValueError("Path must stay within the repository.") from error
    if any(part in EXCLUDED_PARTS for part in candidate.relative_to(repository).parts):
        raise ValueError("Path is excluded from agent access.")
    if candidate.name in EXCLUDED_NAMES or candidate.name.startswith(".env."):
        raise ValueError("Path is excluded from agent access.")
    return candidate


def _pytest_command(command: str, repository: Path) -> list[str]:
    arguments = shlex.split(command)
    if arguments[:1] == ["pytest"]:
        pytest_arguments = arguments[1:]
    elif arguments[:3] in (["python", "-m", "pytest"], ["uv", "run", "pytest"]):
        pytest_arguments = arguments[3:]
    else:
        raise ValueError("Only pytest commands are permitted.")
    target_python = repository / ".venv" / "bin" / "python"
    python = target_python if target_python.is_file() else Path(sys.executable)
    return [str(python), "-m", "pytest", *pytest_arguments]


def run_pytest(
    repository: Path, command_timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run the target repository's full pytest suite."""
    return subprocess.run(
        _pytest_command("pytest", repository),
        cwd=repository,
        env=subprocess_environment(),
        text=True,
        capture_output=True,
        timeout=command_timeout,
        check=False,
    )


def reading_tools(repository: Path) -> list[Callable[..., str]]:
    """Return the tools that inspect a repository without changing it."""

    @tool
    def list_files(path: str = ".") -> str:
        """List non-excluded files and directories below a repository path."""
        target = _inside_repository(repository, path)
        if not target.is_dir():
            raise ValueError("Path is not a directory.")
        entries = [
            entry.relative_to(repository).as_posix()
            for entry in _walk(target, repository)
        ]
        return "\n".join(sorted(entries))

    @tool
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
    """Return the four tools available to an implementation agent."""

    @tool
    def write_file(path: str, content: str) -> str:
        """Create or replace a UTF-8 text file within the repository."""
        target = _inside_repository(repository, path)
        if target.relative_to(repository).parts[:2] == WORKFLOWS:
            raise ValueError("Workflow files cannot be changed.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {target.relative_to(repository)}"

    @tool
    def run_command(command: str) -> str:
        """Run a pytest command in the repository and return its output."""
        try:
            result = subprocess.run(
                _pytest_command(command, repository),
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

    return [*reading_tools(repository), write_file, run_command]

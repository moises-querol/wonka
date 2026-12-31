"""Repository-scoped tools for the agents."""

from __future__ import annotations

import ast
import functools
import platform
import re
import shlex
import subprocess
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from langchain.tools import BaseTool, tool
from langchain_core.tools import ToolException

from wonka.environment import run_module, run_program
from wonka.git import (
    GitError,
    ProtectedChangeError,
    Repository,
    SubmoduleChangeError,
    containing,
    is_protected,
)
from wonka.guidelines import guideline_commands, normalized_command
from wonka.sandbox import SandboxError
from wonka.skills import SkillCommands, permits, repository_skills, skill_commands
from wonka.toolchain import (
    PYTHON,
    ROOT,
    RUST,
    RUST_TARGET,
    Toolchain,
    detect,
    in_folder,
)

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
_WRITING_TOOLS = frozenset({"write_file", "edit_file", "move_file", "delete_file"})
# Ruff flags an agent may pass. Anything else that starts with a dash is refused,
# because several Ruff options read or write a path of the caller's choosing.
RUFF_FLAGS = {
    "check": {"--fix", "--diff", "--statistics"},
    "format": {"--check", "--diff"},
}
# Programs a guideline or skill command may not start: Wonka runs every git
# and code host operation itself.
RESERVED_PROGRAMS = {"git", "gh"}
# Limits on what one tool call returns, so a large file, a long listing, or a
# verbose test run cannot fill the agent's context.
MAX_OUTPUT_CHARS = 20_000
MAX_LISTED_FILES = 500
MAX_MATCHES = 100
MAX_MATCH_CHARS = 200
# run_command has no shell, so it carries out the shell syntax agents write
# most itself: `&&` between commands, `2>&1`, and a final `| tail` or `| head`.
NO_SHELL = (
    "run_command runs commands without a shell. It accepts `&&` between "
    "commands, `2>&1`, and a final `| tail -N` or `| head -N`; run anything "
    "else as separate calls."
)
SHELL_OPERATOR_CHARS = ";&|<>"
# Both output streams are returned anyway.
STDERR_TO_STDOUT = re.compile(r"(?<!\S)2>&1(?!\S)")


def _is_excluded(repository: Path, relative: Path) -> bool:
    return (
        any(part in EXCLUDED_PARTS for part in relative.parts)
        or relative.name in EXCLUDED_NAMES
        or (relative.name.startswith(".env.") and relative.name not in ENV_TEMPLATES)
        or _in_rust_target(repository, relative)
    )


def _in_rust_target(repository: Path, relative: Path) -> bool:
    """Whether a path is in what cargo builds: a Rust folder's `target`.

    `target` is a common folder name elsewhere, so only one beside the
    `Cargo.lock` of a folder Rust's toolchain runs in is hidden.
    """
    parts = relative.parts
    return any(
        part == RUST_TARGET and detect(repository.joinpath(*parts[:index])) == RUST
        for index, part in enumerate(parts)
    )


def _inside_repository(repository: Path, path: str) -> Path:
    candidate = (repository / path).resolve()
    try:
        relative = candidate.relative_to(repository)
    except ValueError as error:
        raise ValueError("Path must stay within the repository.") from error
    if _is_excluded(repository, relative):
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


def written_paths(calls: Iterable[Mapping[str, object]]) -> set[str]:
    """Return the paths logged tool calls tried to change."""
    return {
        path
        for call in calls
        if call.get("tool") in _WRITING_TOOLS
        for field in ("path", "source", "destination")
        if isinstance(path := call.get(field), str)
    }


def refused_writes(
    calls: Iterable[Mapping[str, object]], submodules: Collection[str] = ()
) -> set[str]:
    """Return the files the tools refuse that logged calls tried to change.

    Those are protected ones and those in the `submodules`.
    """
    return {
        path
        for path in written_paths(calls)
        if is_protected(path) or containing(path, submodules)
    }


def _writable(repository: Path, path: str, submodules: Collection[str]) -> Path:
    target = _inside_repository(repository, path)
    relative = target.relative_to(repository)
    if is_protected(relative):
        raise ValueError("Workflow files cannot be changed.")
    if submodule := containing(relative, submodules):
        raise ValueError(
            f"{submodule} is a git submodule: it is read-only and its content is "
            "not checked out, so nothing in it can be changed."
        )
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


# What runs as a module of the clone's interpreter; other commands run as programs.
_PYTHON_MODULES = ("pytest", "ruff")


def _permitted(toolchain: Toolchain) -> str:
    """Name the commands the toolchain lets an agent run in its folder."""
    commands = [*toolchain.checks, *toolchain.lint]
    listed = ", ".join(f"`{command}`" for command in commands)
    return f"{listed or 'no commands'}{toolchain.place}"


def _extra_arguments(arguments: list[str], command: list[str]) -> list[str] | None:
    """Return what follows `command` in `arguments`, or None for another command."""
    if arguments[: len(command)] != command:
        return None
    return arguments[len(command) :]


def _command(command: str, toolchain: Toolchain, repository: Path) -> list[str]:
    """Turn an agent's command into the toolchain command to run.

    `uv` and `python` prefixes are dropped rather than executed. A Python lint
    command keeps Ruff's limited flags and paths inside the toolchain's folder;
    every other command, such as the test or type check, runs as written.
    """
    arguments = shlex.split(command)
    if arguments[:2] in (["uv", "run"], ["python", "-m"]):
        arguments = arguments[2:]
    for check in toolchain.checks:
        check_arguments = shlex.split(check)
        extra = _extra_arguments(arguments, check_arguments)
        if extra is not None:
            return [*check_arguments, *extra]
    directory = toolchain.directory(repository)
    for lint in toolchain.lint:
        lint_arguments = shlex.split(lint)
        extra = _extra_arguments(arguments, lint_arguments)
        if extra is None:
            continue
        if toolchain.name == PYTHON and lint_arguments[0] == "ruff":
            ruff = _ruff_arguments([*lint_arguments[1:], *extra], directory)
            return ["ruff", *ruff]
        return [*lint_arguments, *extra]
    if toolchain.name == PYTHON and arguments[:1] == ["ruff"]:
        # Ruff is the only lint command whose flags and paths are limited.
        return ["ruff", *_ruff_arguments(arguments[1:], directory)]
    raise ValueError(
        f"Only {_permitted(toolchain)}, and commands written in the "
        "repository's guidelines or allowed by its skills are permitted."
    )


def _guideline_command(
    command: str, commands: frozenset[str], skills: SkillCommands | None = None
) -> list[str] | None:
    """Return the arguments of a command the guidelines or skills name.

    Returns None for another. A skill's prefix matches only a command without
    shell syntax, so `&&` cannot add a command the prefix does not cover.
    """
    normalized = normalized_command(command)
    if normalized not in commands and not (
        skills and permits(skills, normalized) and _is_single(command)
    ):
        return None
    arguments = shlex.split(command)
    if arguments[0] in RESERVED_PROGRAMS:
        raise ValueError("Git and code host commands are run by Wonka, not by agents.")
    return arguments


def _is_single(command: str) -> bool:
    """Whether a command has no shell syntax, so it runs as one program."""
    try:
        return _without_shell(command)[0] == [command]
    except ValueError:
        return False


def _all_lines(text: str) -> str:
    return text


def _is_operator(word: str) -> bool:
    """Tell a shell operator, such as `|` or `&&`, from a command's argument."""
    return bool(word) and not word.strip(SHELL_OPERATOR_CHARS)


def _line_filter(words: list[str]) -> Callable[[str], str]:
    """Return what a `tail -N` or `head -N` after a pipe keeps of an output."""
    match words:
        case ["tail" | "head" as program, "-n", count] if count.isdigit():
            pass
        case ["tail" | "head" as program, count] if (
            count.startswith("-") and count[1:].isdigit()
        ):
            count = count[1:]
        case _:
            raise ValueError(NO_SHELL)
    lines = int(count)

    def kept(text: str) -> str:
        split = text.splitlines(keepends=True)
        if program == "tail":
            return "".join(split[max(len(split) - lines, 0) :])
        return "".join(split[:lines])

    return kept


def _without_shell(command: str) -> tuple[list[str], Callable[[str], str]]:
    """Split a command written for a shell into the commands to run in order.

    Also returns what to keep of each output. A command with no shell syntax
    is returned as written, so it still matches a guideline exactly.
    """
    merged = STDERR_TO_STDOUT.sub(" ", command)
    lexer = shlex.shlex(merged, posix=True, punctuation_chars=SHELL_OPERATOR_CHARS)
    lexer.whitespace_split = True
    words = list(lexer)
    if merged == command and not any(map(_is_operator, words)):
        return [command], _all_lines
    keep = _all_lines
    if "|" in words:
        pipe = len(words) - 1 - words[::-1].index("|")
        keep = _line_filter(words[pipe + 1 :])
        words = words[:pipe]
    commands: list[list[str]] = [[]]
    for word in words:
        if word == "&&":
            commands.append([])
        elif _is_operator(word):
            raise ValueError(NO_SHELL)
        else:
            commands[-1].append(word)
    if not all(commands):
        raise ValueError(NO_SHELL)
    return [shlex.join(arguments) for arguments in commands], keep


def _tracked(root: Path, clones: bool) -> list[Path]:
    """Return the files git sees in the clone at `root`.

    With `clones`, `root` holds one clone in each `<owner>/<repo>` folder, and
    their files are returned under those folders.
    """
    if not clones:
        return Repository(root).files()
    return [
        clone.relative_to(root) / name
        for clone in sorted(root.glob("*/*"))
        if (clone / ".git").exists()
        for name in Repository(clone).files()
    ]


def _files(repository: Path, target: Path, clones: bool) -> list[Path]:
    """Return the files at or below a path that an agent may see."""
    below = target.relative_to(repository)
    return [
        name
        for name in _tracked(repository, clones)
        if name.is_relative_to(below) and not _is_excluded(repository, name)
    ]


def _lines_from(text: str, start_line: int, end_line: int | None) -> str:
    """Return a file's lines from one on, cut at a line end when too long.

    `end_line` ends the text at that line, or at the file's last when it is
    beyond it.
    """
    lines = text.splitlines(keepends=True)
    if start_line < 1 or start_line > max(len(lines), 1):
        raise ValueError(f"start_line must be between 1 and {max(len(lines), 1)}.")
    if end_line is not None and end_line < start_line:
        raise ValueError("end_line must not come before start_line.")
    wanted = lines[start_line - 1 : end_line]
    kept: list[str] = []
    size = 0
    for line in wanted:
        if kept and size + len(line) > MAX_OUTPUT_CHARS:
            break
        kept.append(line[:MAX_OUTPUT_CHARS])
        size += len(line)
    last = start_line + len(kept) - 1
    if len(kept) == len(wanted):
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


def agent_tool(function: Callable[..., str]) -> BaseTool:
    """Make a tool that tells the agent about a refused or failed call.

    Without this, one wrong path from the model would end the whole run.
    """

    @functools.wraps(function)
    def reporting(*args: object, **kwargs: object) -> str:
        try:
            return function(*args, **kwargs)
        except (SandboxError, ProtectedChangeError, SubmoduleChangeError):
            raise
        except (ValueError, OSError, GitError) as error:
            raise ToolException(f"Error: {error}") from error

    made = tool(reporting)
    made.handle_tool_error = True
    return made


def reading_tools(repository: Path, *, clones: bool = False) -> list[BaseTool]:
    """Return the tools that inspect a repository without changing it.

    With `clones`, `repository` is a folder holding one clone in each
    `<owner>/<repo>` folder, and the tools read every clone under its path.
    """

    @agent_tool
    def list_files(path: str = ".") -> str:
        """List the files below a repository path, leaving out ignored ones."""
        target = _inside_repository(repository, path)
        if not target.is_dir():
            raise ValueError("Path is not a directory.")
        names = [name.as_posix() for name in _files(repository, target, clones)]
        listing = "\n".join(names[:MAX_LISTED_FILES])
        if len(names) <= MAX_LISTED_FILES:
            return listing
        return (
            f"{listing}\n[{len(names) - MAX_LISTED_FILES} more files are not "
            "shown. List a folder below this one to see its files.]"
        )

    @agent_tool
    def read_file(path: str, start_line: int = 1, end_line: int | None = None) -> str:
        """Read a UTF-8 text file within the repository, from a line on.

        `end_line` stops at that line, so reading one section of a long file
        does not return the whole file. A long read is cut at a line end, with
        a note that says where to continue.
        """
        target = _inside_repository(repository, path)
        if not target.is_file():
            raise ValueError("Path is not a file.")
        return _lines_from(target.read_text(encoding="utf-8"), start_line, end_line)

    @agent_tool
    def search_files(pattern: str, path: str = ".") -> str:
        """Find the lines that match a regular expression below a repository path.

        Returns one `path:line: text` per match.
        """
        try:
            expression = re.compile(pattern)
        except re.error as error:
            raise ValueError(f"Not a regular expression: {error}") from error
        matches: list[str] = []
        for name in _files(repository, _inside_repository(repository, path), clones):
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


def writing_tools(repository: Path) -> list[BaseTool]:
    """Return the tools that inspect and change a repository.

    The submodules are read now: nothing may change them while an agent works.
    """
    submodules = Repository(repository).submodules()

    @agent_tool
    def write_file(path: str, content: str) -> str:
        """Create a UTF-8 text file, or replace all of an existing one."""
        target = _writable(repository, path, submodules)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {target.relative_to(repository)}{_unparsable(target, content)}"

    @agent_tool
    def edit_file(path: str, old_text: str, new_text: str) -> str:
        """Replace one piece of text in a file; `old_text` must occur exactly once."""
        target = _writable(repository, path, submodules)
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

    @agent_tool
    def move_file(source: str, destination: str) -> str:
        """Move or rename a file; the destination must not exist yet."""
        origin = _writable(repository, source, submodules)
        target = _writable(repository, destination, submodules)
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

    @agent_tool
    def delete_file(path: str) -> str:
        """Delete a file from the repository."""
        target = _writable(repository, path, submodules)
        if not target.is_file():
            raise ValueError("Path is not a file.")
        target.unlink()
        return f"Deleted {target.relative_to(repository)}"

    return [
        *reading_tools(repository),
        write_file,
        edit_file,
        move_file,
        delete_file,
    ]


_Run = Callable[[], subprocess.CompletedProcess[str]]


def _is_toolchain_command(command: str, toolchain: Toolchain, repository: Path) -> bool:
    """Whether a command is one of the toolchain's test or lint commands."""
    try:
        _command(command, toolchain, repository)
    except ValueError:
        return False
    return True


def _restore_side_effects(clone: Repository, before: set[str]) -> list[str]:
    """Restore the files a command changed that were unchanged before it ran.

    A formatter run on the whole repository would otherwise put files the
    task never touched into the pull request. Returns the restored paths.
    """
    restored = sorted(clone.dirty_files() - before)
    clone.restore(restored)
    return restored


def _restored_note(restored: Sequence[str]) -> str:
    """Tell the agent which files a command changed and Wonka put back."""
    if not restored:
        return ""
    return (
        "\nThe command changed files your work had not changed, so they were "
        "restored: " + ", ".join(restored)
    )


def repository_tools(
    repository: Path, toolchains: Sequence[Toolchain], command_timeout: int
) -> list[BaseTool]:
    """Return the tools that inspect, change, and check a repository.

    The guidelines' and skills' commands are read now, so an edit to the
    guidelines or a skill cannot permit a command for the agent that made it.
    They run at the root, in the environment of the folder's toolchain, so
    `make web-test` reaches the npm of `web`'s; at the root, that is the root
    toolchain's, or the first one's when the root has none.
    """
    clone = Repository(repository)
    skills = skill_commands(repository_skills(clone))
    commands = guideline_commands(clone) | skills.exact

    def _runner(command: str, folder: str) -> tuple[_Run, bool]:
        """Return the call that runs one permitted command, or refuse it.

        Also returns whether the command is a toolchain's test or lint
        command, which checks the work and so must leave no other file changed.
        """
        arguments = _guideline_command(command, commands, skills)
        if arguments is not None:
            source = toolchains[0] if folder == ROOT else in_folder(toolchains, folder)
            guided = replace(source, folder=ROOT)
            run = functools.partial(
                run_program, repository, guided, arguments, command_timeout
            )
            return run, _is_toolchain_command(command, source, repository)
        toolchain = in_folder(toolchains, folder)
        try:
            arguments = _command(command, toolchain, repository)
        except ValueError as error:
            if len(toolchains) == 1:
                raise
            folders = "; ".join(_permitted(other) for other in toolchains)
            raise ValueError(f"{error} By folder: {folders}.") from error
        if arguments[0] in _PYTHON_MODULES:
            run = functools.partial(
                run_module, repository, toolchain, arguments, command_timeout
            )
        else:
            run = functools.partial(
                run_program,
                repository,
                toolchain,
                arguments,
                command_timeout,
                variables=toolchain.test_variables,
            )
        return run, True

    @agent_tool
    def run_command(command: str, folder: str = ROOT) -> str:
        """Run a toolchain test or lint command, or one the guidelines or skills name.

        A toolchain command runs in `folder`, the folder of the repository its
        toolchain belongs to, such as `web`; the root is `.`. A guideline
        command must be written as the guidelines write it, and a skill's as
        its `allowed-tools` permits it. Both run at the root, with the tools
        of `folder`'s toolchain: pass `web` to run a root target such as
        `make web-test` that needs `web`'s tools.
        Commands joined by `&&` run in order until one fails, and a final
        `| tail -N` or `| head -N` keeps that many lines of each output.
        A test or lint command, such as a formatter, cannot change a file your
        work has not changed: such a file is restored, and the output says so.
        A command that leaves a workflow file or a submodule changed, or a new
        git repository in the clone, stops the run.
        Returns the output; long output is cut to its end.
        """
        if _guideline_command(command, commands, skills) is not None:
            parts, keep = [command], _all_lines
        else:
            parts, keep = _without_shell(command)
        # Every command is checked before the first runs.
        runs = [(part, _runner(part, folder)) for part in parts]
        reports: list[str] = []
        for part, (run, is_check) in runs:
            heading = f"$ {part}\n" if len(runs) > 1 else ""
            before = clone.dirty_files() if is_check else set()
            try:
                result = run()
            except subprocess.TimeoutExpired:
                reports.append(
                    f"{heading}The command did not finish within "
                    f"{command_timeout} seconds."
                )
                break
            finally:
                restored = _restore_side_effects(clone, before) if is_check else []
                # Whatever is left stops the run: code that writes a workflow
                # or a submodule is not the agent's to work around.
                clone.check_protected(committed=False)
            reports.append(
                f"{heading}exit code: {result.returncode}\n"
                f"stdout:\n{_tail(keep(result.stdout))}\n"
                f"stderr:\n{_tail(keep(result.stderr))}" + _restored_note(restored)
            )
            if result.returncode:
                break
        return "\n\n".join(reports)

    return [
        *writing_tools(repository),
        run_command,
    ]

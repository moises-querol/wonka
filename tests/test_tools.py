from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from helpers import commit_file, git

from wonka import environment, tools
from wonka.git import Repository
from wonka.guidelines import guideline_commands
from wonka.toolchain import GO_DEFAULTS, NODE_DEFAULTS, PYTHON_DEFAULTS, Toolchain
from wonka.tools import _command, reading_tools, repository_tools

GO = GO_DEFAULTS
# Git still runs for real where a test fakes the commands the agent runs.
_REAL_RUN = subprocess.run


def _tools(repository: Path, *toolchains: Toolchain) -> dict[str, Any]:
    """Return the tools by name; like every clone Wonka works in, it is a repository."""
    git(repository, "init", "--quiet")
    chosen = toolchains or (PYTHON_DEFAULTS,)
    return {item.name: item for item in repository_tools(repository, chosen, 30)}


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A git repository with one ignored folder."""
    repository = tmp_path / "repo"
    repository.mkdir()
    git(repository, "init", "--initial-branch", "main")
    (repository / ".gitignore").write_text("dist/\n", encoding="utf-8")
    return repository


def test_implementation_tools_include_the_reading_tools(tmp_path: Path) -> None:
    assert [item.name for item in reading_tools(tmp_path)] == [
        "list_files",
        "read_file",
        "search_files",
    ]
    assert list(_tools(tmp_path)) == [
        "list_files",
        "read_file",
        "search_files",
        "write_file",
        "edit_file",
        "move_file",
        "delete_file",
        "run_command",
    ]


def test_a_refused_call_is_reported_to_the_agent_instead_of_raised(
    tmp_path: Path,
) -> None:
    read_file = _tools(tmp_path)["read_file"]

    assert read_file.invoke({"path": "../secret.txt"}) == (
        "Error: Path must stay within the repository."
    )
    assert read_file.invoke({"path": "missing.py"}) == "Error: Path is not a file."
    for secrets in (".env", ".env.local", "config/.env.production"):
        assert read_file.invoke({"path": secrets}) == (
            "Error: Path is excluded from agent access."
        )


@pytest.mark.parametrize("template", [".env.example", ".env.sample", ".env.template"])
def test_an_env_template_can_be_read_and_changed(tmp_path: Path, template: str) -> None:
    (tmp_path / template).write_text("OPENAI_API_KEY=\n", encoding="utf-8")
    tools = _tools(tmp_path)

    tools["edit_file"].invoke(
        {"path": template, "old_text": "\n", "new_text": "\nDEEPSEEK_API_KEY=\n"}
    )

    assert tools["read_file"].invoke({"path": template}) == (
        "OPENAI_API_KEY=\nDEEPSEEK_API_KEY=\n"
    )


def test_read_file_refuses_a_link_that_leaves_the_repository(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    (tmp_path / "outside.txt").write_text("outside secret", encoding="utf-8")
    (repository / "link.txt").symlink_to(tmp_path / "outside.txt")

    result = _tools(repository)["read_file"].invoke({"path": "link.txt"})

    assert result == "Error: Path must stay within the repository."


def test_list_files_shows_tracked_and_new_files_but_not_ignored_ones(
    clone: Path,
) -> None:
    (clone / "pkg").mkdir()
    (clone / "pkg" / "mod.py").write_text("", encoding="utf-8")
    (clone / "uv.lock").write_text("lock", encoding="utf-8")
    git(clone, "add", "--all")
    (clone / "new.py").write_text("", encoding="utf-8")
    (clone / "dist").mkdir()
    (clone / "dist" / "wheel.whl").write_text("", encoding="utf-8")
    (clone / ".env.example").write_text("KEY=", encoding="utf-8")
    (clone / ".env.local").write_text("KEY=secret", encoding="utf-8")
    list_files = _tools(clone)["list_files"]

    assert list_files.invoke({"path": "."}).splitlines() == [
        ".env.example",
        ".gitignore",
        "new.py",
        "pkg/mod.py",
        "uv.lock",
    ]
    assert list_files.invoke({"path": "pkg"}) == "pkg/mod.py"


def test_list_files_reports_a_folder_that_is_not_there(clone: Path) -> None:
    assert _tools(clone)["list_files"].invoke({"path": "nowhere"}) == (
        "Error: Path is not a directory."
    )


def test_list_files_cuts_a_long_listing_and_says_so(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("a.py", "b.py", "c.py"):
        (clone / name).write_text("", encoding="utf-8")
    monkeypatch.setattr(tools, "MAX_LISTED_FILES", 2)

    assert _tools(clone)["list_files"].invoke({"path": "."}).splitlines() == [
        ".gitignore",
        "a.py",
        "[2 more files are not shown. List a folder below this one to see its files.]",
    ]


def test_read_file_cuts_a_long_file_at_a_line_and_continues_from_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "app.py").write_text("A = 1\nB = 2\nC = 3\n", encoding="utf-8")
    monkeypatch.setattr(tools, "MAX_OUTPUT_CHARS", 12)
    read_file = _tools(tmp_path)["read_file"]

    assert read_file.invoke({"path": "app.py"}) == (
        "A = 1\nB = 2\n\n[Cut after line 2 of 3. Call read_file with start_line=3 "
        "for what follows.]"
    )
    assert read_file.invoke({"path": "app.py", "start_line": 3}) == "C = 3\n"
    assert read_file.invoke({"path": "app.py", "start_line": 4}) == (
        "Error: start_line must be between 1 and 3."
    )


def test_read_file_reads_only_the_lines_up_to_end_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "app.py").write_text("A = 1\nB = 2\nC = 3\nD = 4\n", encoding="utf-8")
    read_file = _tools(tmp_path)["read_file"]

    assert read_file.invoke({"path": "app.py", "start_line": 2, "end_line": 3}) == (
        "B = 2\nC = 3\n"
    )
    assert read_file.invoke({"path": "app.py", "start_line": 4, "end_line": 9}) == (
        "D = 4\n"
    )
    assert read_file.invoke({"path": "app.py", "start_line": 3, "end_line": 2}) == (
        "Error: end_line must not come before start_line."
    )
    monkeypatch.setattr(tools, "MAX_OUTPUT_CHARS", 12)
    assert read_file.invoke({"path": "app.py", "start_line": 1, "end_line": 3}) == (
        "A = 1\nB = 2\n\n[Cut after line 2 of 4. Call read_file with start_line=3 "
        "for what follows.]"
    )


def test_read_file_cuts_a_single_line_longer_than_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "data.txt").write_text("x" * 50 + "\nend\n", encoding="utf-8")
    monkeypatch.setattr(tools, "MAX_OUTPUT_CHARS", 10)

    result = _tools(tmp_path)["read_file"].invoke({"path": "data.txt"})

    assert result.startswith("x" * 10 + "\n[Cut after line 1 of 2.")


def test_search_files_finds_matching_lines_but_not_in_ignored_or_excluded_files(
    clone: Path,
) -> None:
    (clone / "pkg").mkdir()
    (clone / "pkg" / "mod.py").write_text(
        "import os\n\ndef load():\n    pass\n", encoding="utf-8"
    )
    (clone / "app.py").write_text("def load_all():\n    pass\n", encoding="utf-8")
    (clone / "dist").mkdir()
    (clone / "dist" / "built.py").write_text("def load(): pass\n", encoding="utf-8")
    (clone / ".env").write_text("def load\n", encoding="utf-8")
    (clone / "image.bin").write_bytes(b"\xff\xfe def load")
    search_files = _tools(clone)["search_files"]

    assert search_files.invoke({"pattern": r"def load\w*\("}).splitlines() == [
        "app.py:1: def load_all():",
        "pkg/mod.py:3: def load():",
    ]
    assert search_files.invoke({"pattern": "def load", "path": "pkg"}) == (
        "pkg/mod.py:3: def load():"
    )
    assert search_files.invoke({"pattern": "nothing like this"}) == "No matches."


def test_search_files_refuses_a_bad_pattern_and_a_path_outside(clone: Path) -> None:
    search_files = _tools(clone)["search_files"]

    assert search_files.invoke({"pattern": "("}).startswith(
        "Error: Not a regular expression:"
    )
    assert search_files.invoke({"pattern": "x", "path": ".."}) == (
        "Error: Path must stay within the repository."
    )


def test_search_files_stops_at_the_match_limit_and_says_so(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (clone / "app.py").write_text("x = 1\nx = 2\nx = 3\n", encoding="utf-8")
    monkeypatch.setattr(tools, "MAX_MATCHES", 2)

    assert _tools(clone)["search_files"].invoke({"pattern": "x ="}).splitlines() == [
        "app.py:1: x = 1",
        "app.py:2: x = 2",
        "[More matches are not shown. Narrow the search.]",
    ]


def test_move_file_renames_a_file_into_a_new_folder(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("A = 1\n", encoding="utf-8")
    (tmp_path / "taken.py").write_text("", encoding="utf-8")
    move_file = _tools(tmp_path)["move_file"]

    assert move_file.invoke({"source": "app.py", "destination": "taken.py"}) == (
        "Error: Destination already exists."
    )
    assert move_file.invoke({"source": "gone.py", "destination": "new.py"}) == (
        "Error: Source is not a file."
    )
    assert move_file.invoke({"source": "app.py", "destination": "pkg/core.py"}) == (
        "Moved app.py to pkg/core.py"
    )
    assert not (tmp_path / "app.py").exists()
    assert (tmp_path / "pkg" / "core.py").read_text(encoding="utf-8") == "A = 1\n"


def test_delete_file_removes_a_file_and_nothing_else(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "old.py").write_text("", encoding="utf-8")
    delete_file = _tools(tmp_path)["delete_file"]

    assert delete_file.invoke({"path": "pkg"}) == "Error: Path is not a file."
    assert delete_file.invoke({"path": "../outside.py"}) == (
        "Error: Path must stay within the repository."
    )
    assert delete_file.invoke({"path": "pkg/old.py"}) == "Deleted pkg/old.py"
    assert not (tmp_path / "pkg" / "old.py").exists()
    assert (tmp_path / "pkg").is_dir()


def test_a_python_file_left_unparsable_is_reported_but_kept(tmp_path: Path) -> None:
    tools = _tools(tmp_path)

    written = tools["write_file"].invoke(
        {"path": "app.py", "content": "VALUES = {1, 2}\n"}
    )
    edited = tools["edit_file"].invoke(
        {"path": "app.py", "old_text": "1, 2}", "new_text": "1, 2}}"}
    )
    notes = tools["write_file"].invoke({"path": "notes.txt", "content": "{"})

    assert written == "Wrote app.py"
    assert edited.startswith("Edited app.py, but Python 3.")
    assert edited.endswith(
        "cannot parse it: line 1: unmatched '}'. Fix it before you finish."
    )
    assert (tmp_path / "app.py").read_text() == "VALUES = {1, 2}}\n"
    assert notes == "Wrote notes.txt"


def test_write_file_creates_folders_and_replaces_content(tmp_path: Path) -> None:
    write_file = _tools(tmp_path)["write_file"]

    assert write_file.invoke({"path": "pkg/app.py", "content": "A = 1\n"}) == (
        "Wrote pkg/app.py"
    )
    write_file.invoke({"path": "pkg/app.py", "content": "A = 2\n"})

    assert (tmp_path / "pkg" / "app.py").read_text(encoding="utf-8") == "A = 2\n"


def test_edit_file_replaces_the_one_matching_piece_of_text(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("A = 1\nB = 1\n", encoding="utf-8")

    result = _tools(tmp_path)["edit_file"].invoke(
        {"path": "app.py", "old_text": "B = 1", "new_text": "B = 2"}
    )

    assert result == "Edited app.py"
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "A = 1\nB = 2\n"


@pytest.mark.parametrize(("old_text", "count"), [(" = 1", 2), ("C = 1", 0), ("", 0)])
def test_edit_file_refuses_text_that_is_not_unique(
    tmp_path: Path, old_text: str, count: int
) -> None:
    (tmp_path / "app.py").write_text("A = 1\nB = 1\n", encoding="utf-8")

    result = _tools(tmp_path)["edit_file"].invoke(
        {"path": "app.py", "old_text": old_text, "new_text": "X"}
    )

    assert result.startswith(f"Error: old_text occurs {count} times")
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "A = 1\nB = 1\n"


@pytest.mark.parametrize(
    "tool", ["write_file", "edit_file", "delete_file", "move_out", "move_in"]
)
def test_writing_tools_refuse_workflow_files(tmp_path: Path, tool: str) -> None:
    workflow = tmp_path / ".github" / "workflows" / "ci.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("on: push\n", encoding="utf-8")
    (tmp_path / "app.yml").write_text("on: pull\n", encoding="utf-8")
    arguments = {
        "write_file": {"path": ".github/workflows/ci.yml", "content": "on: pull"},
        "edit_file": {
            "path": ".github/workflows/ci.yml",
            "old_text": "push",
            "new_text": "pull",
        },
        "delete_file": {"path": ".github/workflows/ci.yml"},
        "move_out": {"source": ".github/workflows/ci.yml", "destination": "ci.yml"},
        "move_in": {"source": "app.yml", "destination": ".github/workflows/new.yml"},
    }
    name = "move_file" if tool.startswith("move") else tool

    result = _tools(tmp_path)[name].invoke(arguments[tool])

    assert result == "Error: Workflow files cannot be changed."
    assert workflow.read_text(encoding="utf-8") == "on: push\n"
    assert not (workflow.parent / "new.yml").exists()


def test_run_command_keeps_the_end_of_long_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "test_sample.py").write_text(
        "def test_fails():\n    assert 1 == 2\n", encoding="utf-8"
    )
    monkeypatch.setattr(tools, "MAX_OUTPUT_CHARS", 60)

    result = _tools(tmp_path)["run_command"].invoke({"command": "pytest -q"})

    assert "exit code: 1" in result
    assert "characters were left out.]" in result
    assert "1 failed" in result
    assert "def test_fails" not in result


def test_run_command_runs_ruff_check_and_format(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("import os\nx=1\n", encoding="utf-8")
    run_command = _tools(tmp_path)["run_command"]

    check = run_command.invoke({"command": "uv run ruff check app.py"})
    formatted = run_command.invoke({"command": "ruff format app.py"})

    assert "exit code: 1" in check
    assert "F401" in check
    assert "exit code: 0" in formatted
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "import os\n\nx = 1\n"


def test_a_formatter_leaves_files_the_work_has_not_changed_as_they_were(
    clone: Path,
) -> None:
    commit_file(clone, "untouched.py", "a=1\n")
    commit_file(clone, "edited.py", "b=1\n")
    (clone / "edited.py").write_text("b=2\n", encoding="utf-8")
    (clone / "new.py").write_text("c=3\n", encoding="utf-8")

    result = _tools(clone)["run_command"].invoke({"command": "ruff format"})

    assert (clone / "untouched.py").read_text(encoding="utf-8") == "a=1\n"
    assert (clone / "edited.py").read_text(encoding="utf-8") == "b = 2\n"
    assert (clone / "new.py").read_text(encoding="utf-8") == "c = 3\n"
    assert result.endswith(
        "The command changed files your work had not changed, so they were "
        "restored: untouched.py"
    )


def test_a_test_command_cannot_leave_a_new_file_behind(clone: Path) -> None:
    (clone / "test_sample.py").write_text(
        "from pathlib import Path\n\n\n"
        "def test_writes():\n"
        "    (Path(__file__).parent / 'leftover.txt').write_text('x')\n",
        encoding="utf-8",
    )

    result = _tools(clone)["run_command"].invoke({"command": "pytest -q"})

    assert "exit code: 0" in result
    assert not (clone / "leftover.txt").exists()
    assert result.endswith("restored: leftover.txt")


def test_a_guideline_command_keeps_the_files_it_changes(clone: Path) -> None:
    (clone / "AGENTS.md").write_text("Run `sh lock.sh`.\n", encoding="utf-8")
    (clone / "lock.sh").write_text("echo pinned > uv.lock\n", encoding="utf-8")

    result = _tools(clone)["run_command"].invoke({"command": "sh lock.sh"})

    assert (clone / "uv.lock").read_text(encoding="utf-8") == "pinned\n"
    assert "restored" not in result


def test_run_command_keeps_the_lines_a_final_tail_or_head_asks_for(
    tmp_path: Path,
) -> None:
    (tmp_path / "test_sample.py").write_text(
        "def test_fails():\n    assert 1 == 2\n", encoding="utf-8"
    )
    run_command = _tools(tmp_path)["run_command"]

    tail = run_command.invoke({"command": "uv run pytest -q 2>&1 | tail -1"})
    head = run_command.invoke({"command": "pytest -q 2>&1 | head -n 1"})

    tail_stdout = tail.split("stdout:\n")[1].split("\nstderr:")[0]
    head_stdout = head.split("stdout:\n")[1].split("\nstderr:")[0]
    assert tail.startswith("exit code: 1\n")
    assert len(tail_stdout.splitlines()) == 1
    assert "1 failed" in tail_stdout
    assert len(head_stdout.splitlines()) == 1
    assert "1 failed" not in head_stdout


def test_run_command_runs_commands_joined_by_and_until_one_fails(
    tmp_path: Path,
) -> None:
    (tmp_path / "app.py").write_text("import os\n", encoding="utf-8")
    run_command = _tools(tmp_path)["run_command"]

    passed = run_command.invoke({"command": "ruff format app.py && pytest -q"})
    failed = run_command.invoke({"command": "ruff check app.py && ruff format app.py"})

    assert passed.startswith("$ ruff format app.py\nexit code: 0")
    assert "\n\n$ pytest -q\nexit code: 5" in passed
    assert failed.startswith("$ ruff check app.py\nexit code: 1")
    assert "$ ruff format" not in failed


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q > out.txt",
        "pytest -q | grep failed",
        "pytest -q; ruff check .",
        "pytest -q 2>/dev/null",
        "pytest -q | tail",
        "pytest -q &&",
    ],
)
def test_run_command_refuses_other_shell_syntax(tmp_path: Path, command: str) -> None:
    assert _tools(tmp_path)["run_command"].invoke({"command": command}) == (
        f"Error: {tools.NO_SHELL}"
    )


def test_run_command_checks_every_joined_command_before_running_one(
    tmp_path: Path,
) -> None:
    (tmp_path / "app.py").write_text("x=1\n", encoding="utf-8")

    result = _tools(tmp_path)["run_command"].invoke(
        {"command": "ruff format app.py && git status"}
    )

    assert result.startswith("Error: Only `pytest`, `ruff check`")
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "x=1\n"


@pytest.mark.parametrize(
    "command",
    ["git status", "uv sync", "uv run --with requests pytest", "python script.py"],
)
def test_run_command_refuses_everything_but_pytest_ruff_and_guideline_commands(
    tmp_path: Path, command: str
) -> None:
    assert _tools(tmp_path)["run_command"].invoke({"command": command}) == (
        "Error: Only `pytest`, `ruff check`, `ruff format`, and commands "
        "written in the repository's guidelines are permitted."
    )


def test_guideline_commands_are_code_spans_and_code_block_lines(
    tmp_path: Path,
) -> None:
    (tmp_path / "AGENTS.md").write_text(
        "# Commands\n```sh\nmake test\nmake lint    # what CI runs\n```\n"
        "Run `uv run  pyright` before you finish.\n",
        encoding="utf-8",
    )
    (tmp_path / "CONTRIBUTING.md").write_text("Use `tox -e lint`.\n", "utf-8")

    assert guideline_commands(Repository(tmp_path)) == {
        "make test",
        "make lint",
        "uv run pyright",
        "tox -e lint",
    }


def test_run_command_runs_a_guideline_command_without_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GH_TOKEN", "secret")
    (tmp_path / "AGENTS.md").write_text(
        "Run `sh check.sh` before you finish.\n", encoding="utf-8"
    )
    (tmp_path / "check.sh").write_text(
        'echo "token=${GH_TOKEN:-none} frozen=$UV_FROZEN"\nexit 3\n',
        encoding="utf-8",
    )

    result = _tools(tmp_path)["run_command"].invoke({"command": "sh  check.sh"})

    assert "exit code: 3" in result
    assert "token=none frozen=1" in result


def test_a_guideline_added_during_a_round_permits_nothing(tmp_path: Path) -> None:
    run_command = _tools(tmp_path)["run_command"]
    (tmp_path / "AGENTS.md").write_text("Run `sh check.sh`.\n", encoding="utf-8")

    assert run_command.invoke({"command": "sh check.sh"}).startswith(
        "Error: Only `pytest`, `ruff check`"
    )


def test_a_guideline_cannot_permit_git_or_github_commands(tmp_path: Path) -> None:
    (tmp_path / "AGENTS.md").write_text(
        "Run `git push` and `gh pr create`.\n", encoding="utf-8"
    )
    run_command = _tools(tmp_path)["run_command"]

    for command in ("git push", "gh pr create"):
        assert run_command.invoke({"command": command}) == (
            "Error: Git and GitHub commands are run by Wonka, not by agents."
        )


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        ("ruff rule F401", "Only `ruff check` and `ruff format` are permitted."),
        ("ruff check --config /tmp/x.toml", "Ruff option --config is not permitted."),
        ("ruff format --diff ../outside.py", "Path must stay within the repository."),
        ("ruff check .env", "Path is excluded from agent access."),
    ],
)
def test_ruff_is_limited_to_checking_and_formatting_inside_the_repository(
    tmp_path: Path, command: str, reason: str
) -> None:
    assert _tools(tmp_path)["run_command"].invoke({"command": command}) == (
        f"Error: {reason}"
    )


@pytest.mark.parametrize(
    "command",
    ["pytest tests -q", "uv run pytest tests -q", "python -m pytest tests -q"],
)
def test_uv_and_python_prefixes_are_dropped_not_executed(
    tmp_path: Path, command: str
) -> None:
    assert _command(command, PYTHON_DEFAULTS, tmp_path) == ["pytest", "tests", "-q"]


def test_a_go_toolchain_accepts_its_test_and_lint_commands(tmp_path: Path) -> None:
    go = Toolchain(
        name=GO.name,
        image=GO.image,
        install=GO.install,
        test=GO.test,
        lint=("golangci-lint run",),
        test_variables=GO.test_variables,
    )

    assert _command("go test ./...", go, tmp_path) == ["go", "test", "./..."]
    assert _command("go test ./... -run TestAdd", go, tmp_path) == [
        "go",
        "test",
        "./...",
        "-run",
        "TestAdd",
    ]
    assert _command("golangci-lint run", go, tmp_path) == ["golangci-lint", "run"]


def test_a_python_toolchains_overridden_test_runs_as_a_program(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran: list[list[str]] = []

    def fake_run(arguments: list[str], **kwargs: Any) -> object:
        if arguments[0] == "git":
            return _REAL_RUN(arguments, **kwargs)
        ran.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(environment.subprocess, "run", fake_run)
    tools = _tools(tmp_path, replace(PYTHON_DEFAULTS, test="make test"))

    tools["run_command"].invoke({"command": "make test"})

    assert ran == [["make", "test"]]


def test_a_go_toolchain_refuses_pytest_and_ruff(tmp_path: Path) -> None:
    for command in ("pytest", "ruff check"):
        with pytest.raises(ValueError, match=r"`go test \./\.\.\.`"):
            _command(command, GO, tmp_path)


def test_a_python_toolchain_refuses_a_go_test(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="`pytest`"):
        _command("go test ./...", PYTHON_DEFAULTS, tmp_path)


def test_tests_run_without_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GH_TOKEN", "secret")
    (tmp_path / "test_env.py").write_text(
        "import os\n\n\ndef test_no_credentials():\n"
        "    assert 'GH_TOKEN' not in os.environ\n"
        "    assert 'OPENAI_API_KEY' not in os.environ\n",
        encoding="utf-8",
    )

    assert "exit code: 0" in _tools(tmp_path)["run_command"].invoke(
        {"command": "pytest -q"}
    )
    assert not (tmp_path / "__pycache__").exists()


def test_run_command_reports_a_timeout_to_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def timed_out(arguments: list[str], **kwargs: Any) -> object:
        if arguments[0] == "git":
            return _REAL_RUN(arguments, **kwargs)
        raise subprocess.TimeoutExpired(arguments, 30)

    monkeypatch.setattr(environment.subprocess, "run", timed_out)

    assert "did not finish within 30 seconds" in _tools(tmp_path)["run_command"].invoke(
        {"command": "pytest"}
    )


@pytest.mark.parametrize(
    ("command", "arguments"),
    [
        ("npm test", ["npm", "test"]),
        ("npm test -- --grep widget", ["npm", "test", "--", "--grep", "widget"]),
        ("npm run lint", ["npm", "run", "lint"]),
    ],
)
def test_node_runs_its_test_and_lint_scripts(
    tmp_path: Path, command: str, arguments: list[str]
) -> None:
    node = replace(NODE_DEFAULTS, lint=("npm run lint",))

    assert _command(command, node, tmp_path) == arguments


@pytest.mark.parametrize(
    "command", ["npm install left-pad", "npx eslint .", "npm run build", "npm start"]
)
def test_node_refuses_installs_and_other_scripts(tmp_path: Path, command: str) -> None:
    node = replace(NODE_DEFAULTS, lint=("npm run lint",))

    with pytest.raises(ValueError, match="Only `npm test`, `npm run lint`"):
        _command(command, node, tmp_path)


def test_node_without_a_lint_script_refuses_npm_run_lint(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Only `npm test`, and commands"):
        _command("npm run lint", NODE_DEFAULTS, tmp_path)


def _where(folder: Path) -> None:
    """Write a script that prints the folder it runs in."""
    folder.mkdir(exist_ok=True)
    (folder / "where.sh").write_text("pwd\n", encoding="utf-8")


def test_run_command_runs_a_toolchain_command_in_the_folder_it_names(
    tmp_path: Path,
) -> None:
    _where(tmp_path)
    _where(tmp_path / "web")
    root = Toolchain("custom", None, "", "sh where.sh")
    web = replace(root, folder="web")
    run_command = _tools(tmp_path, root, web)["run_command"]

    at_root = run_command.invoke({"command": "sh where.sh"})
    in_web = run_command.invoke({"command": "sh where.sh", "folder": "web"})

    assert f"stdout:\n{tmp_path}\n" in at_root
    assert f"stdout:\n{tmp_path / 'web'}\n" in in_web


def test_run_command_refuses_a_folder_without_a_toolchain(tmp_path: Path) -> None:
    run_command = _tools(tmp_path)["run_command"]

    result = run_command.invoke({"command": "pytest", "folder": "docs"})

    assert result == (
        "Error: No toolchain runs in `docs`; these folders have one: `.`."
    )


def test_a_refused_command_lists_what_each_folder_permits(tmp_path: Path) -> None:
    web = replace(NODE_DEFAULTS, lint=("npm run lint",), folder="web")
    run_command = _tools(tmp_path, PYTHON_DEFAULTS, web)["run_command"]

    result = run_command.invoke({"command": "pytest", "folder": "web"})

    assert "Only `npm test`, `npm run lint` in web/" in result
    assert "By folder: `pytest`, `ruff check`, `ruff format`; `npm test`" in result


def test_a_guideline_command_runs_at_the_root_whatever_the_toolchains(
    tmp_path: Path,
) -> None:
    _where(tmp_path)
    (tmp_path / "AGENTS.md").write_text("Run `sh where.sh`.\n", encoding="utf-8")
    web = Toolchain("custom", None, "", "true", folder="web")

    result = _tools(tmp_path, web)["run_command"].invoke(
        {"command": "sh where.sh", "folder": "web"}
    )

    assert f"stdout:\n{tmp_path}\n" in result


def test_a_guideline_command_runs_with_the_tools_of_the_folder_it_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "AGENTS.md").write_text("Run `make web-test`.\n", encoding="utf-8")
    web = replace(NODE_DEFAULTS, image="node-image", folder="web")
    calls: list[Toolchain] = []

    def fake_run(
        repository: Path, toolchain: Toolchain, arguments: list[str], timeout: int
    ) -> subprocess.CompletedProcess[str]:
        calls.append(toolchain)
        return subprocess.CompletedProcess(arguments, 0, "ok", "")

    monkeypatch.setattr(tools, "run_program", fake_run)
    run_command = _tools(tmp_path, PYTHON_DEFAULTS, web)["run_command"]

    run_command.invoke({"command": "make web-test", "folder": "web"})
    run_command.invoke({"command": "make web-test"})

    assert [(call.image, call.folder) for call in calls] == [
        ("node-image", "."),
        (PYTHON_DEFAULTS.image, "."),
    ]

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from conftest import git

from wonka import tools
from wonka.tools import _command, reading_tools, repository_tools


def _tools(repository: Path) -> dict[str, object]:
    return {item.name: item for item in repository_tools(repository, 30)}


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
    ]
    assert list(_tools(tmp_path)) == [
        "list_files",
        "read_file",
        "write_file",
        "edit_file",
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
    assert read_file.invoke({"path": ".env"}) == (
        "Error: Path is excluded from agent access."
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
    list_files = _tools(clone)["list_files"]

    assert list_files.invoke({"path": "."}).splitlines() == [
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


@pytest.mark.parametrize("tool", ["write_file", "edit_file"])
def test_writing_tools_refuse_workflow_files(tmp_path: Path, tool: str) -> None:
    workflow = tmp_path / ".github" / "workflows" / "ci.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_text("on: push\n", encoding="utf-8")
    arguments = {
        "write_file": {"path": ".github/workflows/ci.yml", "content": "on: pull"},
        "edit_file": {
            "path": ".github/workflows/ci.yml",
            "old_text": "push",
            "new_text": "pull",
        },
    }

    result = _tools(tmp_path)[tool].invoke(arguments[tool])

    assert result == "Error: Workflow files cannot be changed."
    assert workflow.read_text(encoding="utf-8") == "on: push\n"


def test_run_command_runs_pytest(tmp_path: Path) -> None:
    (tmp_path / "test_sample.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )

    assert "exit code: 0" in _tools(tmp_path)["run_command"].invoke(
        {"command": "pytest -q"}
    )


def test_run_command_runs_ruff_check_and_format(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("import os\nx=1\n", encoding="utf-8")
    run_command = _tools(tmp_path)["run_command"]

    check = run_command.invoke({"command": "uv run ruff check app.py"})
    formatted = run_command.invoke({"command": "ruff format app.py"})

    assert "exit code: 1" in check
    assert "F401" in check
    assert "exit code: 0" in formatted
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "import os\n\nx = 1\n"


@pytest.mark.parametrize(
    "command",
    ["git status", "uv sync", "uv run --with requests pytest", "python script.py"],
)
def test_run_command_refuses_everything_but_pytest_and_ruff(
    tmp_path: Path, command: str
) -> None:
    assert _tools(tmp_path)["run_command"].invoke({"command": command}) == (
        "Error: Only pytest and ruff commands are permitted."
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


def test_commands_run_with_the_target_virtual_environment(tmp_path: Path) -> None:
    target_python = tmp_path / ".venv" / "bin" / "python"
    target_python.parent.mkdir(parents=True)
    target_python.touch()

    assert _command("pytest -q", tmp_path) == [str(target_python), "-m", "pytest", "-q"]
    assert _command("ruff check src", tmp_path)[:4] == [
        str(target_python),
        "-m",
        "ruff",
        "check",
    ]


@pytest.mark.parametrize(
    "command", ["uv run pytest tests -q", "python -m pytest tests -q"]
)
def test_uv_and_python_prefixes_are_dropped_not_executed(
    tmp_path: Path, command: str
) -> None:
    assert _command(command, tmp_path)[1:] == ["-m", "pytest", "tests", "-q"]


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
    assert tools.run_pytest(tmp_path, 30).returncode == 0
    assert not (tmp_path / "__pycache__").exists()


def test_run_command_reports_a_timeout_to_the_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def timed_out(arguments: list[str], **kwargs: object) -> object:
        raise subprocess.TimeoutExpired(arguments, 30)

    monkeypatch.setattr(tools.subprocess, "run", timed_out)

    assert "did not finish within 30 seconds" in _tools(tmp_path)["run_command"].invoke(
        {"command": "pytest"}
    )

"""The agents' tools in a Rust folder: its cargo commands and its hidden target."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from helpers import PYTHON_DEFAULTS, RUST_DEFAULTS, git

from wonka.toolchain import Toolchain
from wonka.tools import _command, repository_tools

RUST_LINTS = ("cargo clippy --workspace --locked", "cargo fmt --check")
# A repository whose image has clippy and rustfmt lists them in its section.
LINTED = replace(RUST_DEFAULTS, lint=RUST_LINTS)


def _tools(repository: Path, *toolchains: Toolchain) -> dict[str, Any]:
    """Return the tools by name of a git repository with these toolchains."""
    if not (repository / ".git").is_dir():
        git(repository, "init", "--quiet")
    chosen = toolchains or (RUST_DEFAULTS,)
    return {item.name: item for item in repository_tools(repository, chosen, 30)}


def _crate(folder: Path) -> None:
    """Make a Rust folder with a build in its target."""
    (folder / "Cargo.toml").write_text('[package]\nname = "w"\n', encoding="utf-8")
    (folder / "Cargo.lock").write_text("version = 4\n", encoding="utf-8")
    (folder / "src").mkdir()
    (folder / "src" / "lib.rs").write_text("pub fn widget() {}\n", encoding="utf-8")
    (folder / "target" / "debug").mkdir(parents=True)
    (folder / "target" / "debug" / "notes.txt").write_text("widget\n", "utf-8")


@pytest.mark.parametrize(
    ("command", "arguments"),
    [
        (
            "cargo test --workspace --locked",
            ["cargo", "test", "--workspace", "--locked"],
        ),
        (
            "cargo test --workspace --locked adds_two",
            ["cargo", "test", "--workspace", "--locked", "adds_two"],
        ),
        (
            "cargo test --workspace --locked -- --nocapture",
            ["cargo", "test", "--workspace", "--locked", "--", "--nocapture"],
        ),
        (
            "cargo clippy --workspace --locked",
            ["cargo", "clippy", "--workspace", "--locked"],
        ),
        ("cargo fmt --check", ["cargo", "fmt", "--check"]),
    ],
)
def test_rust_runs_its_test_with_extra_arguments_and_its_lints(
    tmp_path: Path, command: str, arguments: list[str]
) -> None:
    assert _command(command, LINTED, tmp_path) == arguments


@pytest.mark.parametrize(
    "command",
    [
        "cargo install ripgrep",
        "cargo add serde",
        "cargo update",
        "cargo run",
        "cargo build",
        "cargo test",
        "cargo fmt",
    ],
)
def test_rust_refuses_every_other_cargo_command(tmp_path: Path, command: str) -> None:
    with pytest.raises(ValueError, match=r"Only `cargo test --workspace --locked`"):
        _command(command, LINTED, tmp_path)


def test_the_shipped_rust_toolchain_has_no_lints_to_run(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"--locked`, and commands"):
        _command("cargo clippy --workspace --locked", RUST_DEFAULTS, tmp_path)


def test_agents_can_neither_read_nor_write_a_rust_folders_target(
    tmp_path: Path,
) -> None:
    _crate(tmp_path)
    tools = _tools(tmp_path)
    excluded = "Error: Path is excluded from agent access."

    assert tools["read_file"].invoke({"path": "target/debug/notes.txt"}) == excluded
    assert tools["write_file"].invoke({"path": "target/x.rs", "content": ""}) == (
        excluded
    )
    assert "target" not in tools["list_files"].invoke({"path": "."})
    assert tools["search_files"].invoke({"pattern": "widget"}) == (
        "src/lib.rs:1: pub fn widget() {}"
    )
    assert tools["read_file"].invoke({"path": "src/lib.rs"}).startswith("pub fn")


def test_a_rust_folders_target_is_hidden_below_the_root_too(tmp_path: Path) -> None:
    (tmp_path / "cli").mkdir()
    _crate(tmp_path / "cli")
    read_file = _tools(tmp_path, PYTHON_DEFAULTS)["read_file"]

    assert read_file.invoke({"path": "cli/target/debug/notes.txt"}) == (
        "Error: Path is excluded from agent access."
    )


def test_a_target_folder_outside_a_rust_folder_stays_readable(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "plan.md").write_text("Ship it.\n", encoding="utf-8")
    tools = _tools(tmp_path, PYTHON_DEFAULTS)

    assert tools["read_file"].invoke({"path": "target/plan.md"}) == "Ship it.\n"
    assert "target/plan.md" in tools["list_files"].invoke({"path": "."})

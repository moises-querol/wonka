from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import RUST_DEFAULTS, RUST_IMAGE, configure, git

from wonka.toolchain import (
    GO,
    NODE,
    PYTHON,
    RUST,
    ToolchainError,
    detect,
    resolve,
    rust_version,
    uncovered,
)

SLUG = "acme/widgets"


def write_crate(
    folder: Path, *, lock: bool = True, ignored: bool = True, init: bool = True
) -> None:
    """Make a Rust crate: a Cargo.toml, its lock, and a .gitignore of target/.

    Without `init`, it is a folder of a clone made separately.
    """
    if init:
        git(folder, "init", "--quiet")
    if ignored:
        (folder / ".gitignore").write_text("/target\n", encoding="utf-8")
    (folder / "Cargo.toml").write_text(
        '[package]\nname = "widgets"\nversion = "0.1.0"\n', encoding="utf-8"
    )
    if lock:
        (folder / "Cargo.lock").write_text("version = 4\n", encoding="utf-8")


def test_cargo_lock_names_rust_after_uv_lock_and_go_mod_and_before_node(
    tmp_path: Path,
) -> None:
    (tmp_path / "Cargo.lock").write_text("version = 4\n", encoding="utf-8")
    assert detect(tmp_path) == RUST

    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")
    assert detect(tmp_path) == RUST

    (tmp_path / "go.mod").write_text("module example.com/w\n", encoding="utf-8")
    assert detect(tmp_path) == GO

    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    assert detect(tmp_path) == PYTHON


def test_rust_installs_locked_and_tests_the_workspace_in_the_rust_image(
    tmp_path: Path,
) -> None:
    write_crate(tmp_path)

    (resolved,) = resolve(tmp_path, SLUG)

    assert resolved == RUST_DEFAULTS
    assert resolved.image == "docker.io/library/rust:1"
    assert resolved.install == "cargo fetch --locked"
    assert resolved.test == "cargo test --workspace --locked"
    # The official image has neither clippy nor rustfmt.
    assert resolved.lint == ()


@pytest.mark.parametrize(
    ("name", "text", "image"),
    [
        ("rust-toolchain.toml", '[toolchain]\nchannel = "1.85"\n', "rust:1.85"),
        ("rust-toolchain.toml", '[toolchain]\nchannel = "1.85.0"\n', "rust:1.85"),
        ("rust-toolchain", "1.84.1\n", "rust:1.84"),
        ("rust-toolchain", '[toolchain]\nchannel = "1.83"\n', "rust:1.83"),
        ("rust-toolchain.toml", '[toolchain]\nchannel = "stable"\n', "rust:1"),
        ("rust-toolchain.toml", '[toolchain]\nchannel = "nightly"\n', "rust:1"),
        ("rust-toolchain", "beta\n", "rust:1"),
        ("rust-toolchain.toml", "[toolchain]\n", "rust:1"),
    ],
)
def test_the_rust_image_takes_the_channel_of_the_toolchain_file(
    tmp_path: Path, name: str, text: str, image: str
) -> None:
    write_crate(tmp_path)
    (tmp_path / name).write_text(text, encoding="utf-8")

    (resolved,) = resolve(tmp_path, SLUG)

    assert resolved.image == f"docker.io/library/{image}"


def test_rust_toolchain_toml_comes_before_rust_toolchain() -> None:
    files = {
        "rust-toolchain.toml": '[toolchain]\nchannel = "1.85"\n',
        "rust-toolchain": "1.80\n",
    }

    assert rust_version(files.get) == "1.85"
    assert rust_version({}.get) is None


def test_a_toolchains_rust_image_replaces_the_shipped_one(tmp_path: Path) -> None:
    write_crate(tmp_path)
    configure('[toolchains.rust]\nimage = "localhost/rust-lints:{version}"\n')

    (resolved,) = resolve(tmp_path, SLUG)

    assert resolved.image == "localhost/rust-lints:1"


def test_a_repository_section_adds_the_rust_lints(tmp_path: Path) -> None:
    write_crate(tmp_path)
    configure(
        '[repositories."acme/widgets"]\nimage = "localhost/rust-lints"\n'
        'lint = ["cargo clippy --workspace --locked", "cargo fmt --check"]\n'
    )

    (resolved,) = resolve(tmp_path, SLUG)

    assert resolved.image == "localhost/rust-lints"
    assert resolved.lint == ("cargo clippy --workspace --locked", "cargo fmt --check")


def test_cargo_toml_without_its_lock_names_the_lock_and_the_section(
    tmp_path: Path,
) -> None:
    write_crate(tmp_path, lock=False)

    with pytest.raises(
        ToolchainError, match=r'Cargo\.lock.*\[repositories\."acme/widgets"\]'
    ):
        resolve(tmp_path, SLUG)


def test_cargo_toml_without_its_lock_stops_even_with_a_node_folder(
    tmp_path: Path,
) -> None:
    write_crate(tmp_path, lock=False)
    web = tmp_path / "web"
    web.mkdir()
    (web / "package.json").write_text(
        json.dumps({"scripts": {"test": "jest"}}), encoding="utf-8"
    )
    (web / "package-lock.json").write_text("{}", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("/target\nnode_modules/\n", encoding="utf-8")

    with pytest.raises(ToolchainError, match=r"no Cargo\.lock"):
        resolve(tmp_path, SLUG)


def test_a_section_with_commands_runs_a_crate_without_its_lock(
    tmp_path: Path,
) -> None:
    write_crate(tmp_path, lock=False)
    configure(
        '[repositories."acme/widgets"]\nimage = "localhost/rust"\n'
        'install = "cargo fetch"\ntest = "cargo test"\n'
    )

    (resolved,) = resolve(tmp_path, SLUG)

    assert (resolved.image, resolved.install, resolved.test) == (
        "localhost/rust",
        "cargo fetch",
        "cargo test",
    )


def test_a_rust_folder_that_does_not_ignore_its_target_names_gitignore(
    tmp_path: Path,
) -> None:
    write_crate(tmp_path, ignored=False)

    with pytest.raises(ToolchainError, match=r"does not ignore target.*\.gitignore"):
        resolve(tmp_path, SLUG)


def test_a_rust_folder_must_ignore_its_own_target(tmp_path: Path) -> None:
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (tmp_path / "cli").mkdir()
    write_crate(tmp_path / "cli", ignored=False, init=False)
    git(tmp_path, "init", "--quiet")

    with pytest.raises(ToolchainError, match=r"does not ignore cli/target"):
        resolve(tmp_path, SLUG)

    (tmp_path / "cli" / ".gitignore").write_text("target/\n", encoding="utf-8")
    python, cli = resolve(tmp_path, SLUG)

    assert python.name == PYTHON
    assert cli == replace(RUST_DEFAULTS, folder="cli", image=RUST_IMAGE)


def test_a_crate_with_a_node_app_keeps_rust_at_the_root(tmp_path: Path) -> None:
    write_crate(tmp_path)
    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"test": "jest"}}), encoding="utf-8"
    )
    (tmp_path / "package-lock.json").write_text("{}", encoding="utf-8")

    assert detect(tmp_path) == RUST


def test_githubs_rust_counts_as_covered_by_the_rust_toolchain() -> None:
    assert uncovered({"Rust": 80, "Shell": 20}, {RUST}) == []
    assert uncovered({"Python": 50, "Rust": 50}, {PYTHON}) == ["Rust"]
    assert uncovered({"Rust": 50, "TypeScript": 50}, {RUST, NODE}) == []


def test_no_lock_file_names_cargo_lock_among_the_ones_to_commit(
    tmp_path: Path,
) -> None:
    with pytest.raises(ToolchainError, match=r"go\.mod, Cargo\.lock, or package"):
        resolve(tmp_path, SLUG)

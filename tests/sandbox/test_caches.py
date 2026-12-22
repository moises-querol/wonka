from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import (
    GO_DEFAULTS,
    NODE_DEFAULTS,
    PYTHON_DEFAULTS,
    RUST_DEFAULTS,
    workspace_clone,
)

from wonka import environment
from wonka.environment import install_dependencies
from wonka.toolchain import Toolchain

# The repository an issue of acme/widgets changes, as `[github] code_repositories`
# or a target label may name.
OTHER = "acme/gadgets"


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record each `podman run`; any other podman call succeeds printing nothing."""
    calls: list[list[str]] = []

    def fake_run(arguments: list[str], **kwargs: object) -> object:
        if arguments[:2] == ["podman", "run"]:
            calls.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(environment.subprocess, "run", fake_run)
    return calls


def mounts(arguments: list[str]) -> dict[Path, str]:
    """Return each folder a podman call mounts, with its mode."""
    found: dict[Path, str] = {}
    for index, argument in enumerate(arguments):
        if argument == "--volume":
            source, _, mode = arguments[index + 1].split(":")
            found[Path(source)] = mode
    return found


def variables(arguments: list[str]) -> dict[str, str]:
    pairs = [
        arguments[index + 1]
        for index, argument in enumerate(arguments)
        if argument == "--env"
    ]
    return dict(pair.split("=", 1) for pair in pairs)


def other(toolchain: Toolchain) -> Toolchain:
    return replace(toolchain, slug=OTHER)


@pytest.mark.parametrize(
    "toolchain",
    [GO_DEFAULTS, RUST_DEFAULTS, NODE_DEFAULTS, PYTHON_DEFAULTS],
    ids=lambda toolchain: toolchain.name,
)
def test_a_command_after_the_install_writes_no_cache_another_issue_reads(
    tmp_path: Path, runs: list[list[str]], toolchain: Toolchain
) -> None:
    clone = workspace_clone(tmp_path)
    # The Python an install downloaded, which later commands mount.
    (tmp_path / "workspace" / "acme" / "widgets" / ".uv-cache" / "python").mkdir(
        parents=True
    )

    environment.run_program(clone, toolchain, ["make", "check"], 30)

    (call,) = runs
    writable = [folder for folder, mode in mounts(call).items() if mode == "rw"]
    assert all(folder.is_relative_to(clone.parent) for folder in writable)


def test_go_tests_read_the_shared_modules_and_build_into_their_issues_cache(
    tmp_path: Path, runs: list[list[str]]
) -> None:
    first = workspace_clone(tmp_path)
    second = first.parent.parent / "8" / "repo"
    second.mkdir(parents=True)
    shared = tmp_path / "workspace" / "acme" / "widgets" / ".go-cache"

    for clone in (first, second):
        environment.run_tests(clone, GO_DEFAULTS, "go test ./...", 30)

    for clone, call in zip((first, second), runs, strict=True):
        build = clone.parent / ".go-build"
        assert mounts(call)[shared] == "ro"
        assert mounts(call)[build] == "rw"
        assert variables(call)["GOMODCACHE"] == str(shared / "mod")
        assert variables(call)["GOCACHE"] == str(build)


def test_the_go_install_fills_the_shared_modules_and_its_issues_build_cache(
    tmp_path: Path, runs: list[list[str]]
) -> None:
    clone = workspace_clone(tmp_path)
    shared = tmp_path / "workspace" / "acme" / "widgets" / ".go-cache"

    install_dependencies(clone, (GO_DEFAULTS,), 60, ())

    (call,) = runs
    assert mounts(call)[shared] == "rw"
    assert mounts(call)[clone.parent / ".go-build"] == "rw"


@pytest.mark.parametrize(
    ("toolchain", "cache"),
    [
        (GO_DEFAULTS, ".go-cache"),
        (RUST_DEFAULTS, ".cargo-cache"),
        (NODE_DEFAULTS, ".npm-cache"),
        (PYTHON_DEFAULTS, ".uv-cache"),
    ],
    ids=lambda value: value if isinstance(value, str) else value.name,
)
def test_an_issue_on_another_repository_uses_that_repositorys_caches(
    tmp_path: Path, runs: list[list[str]], toolchain: Toolchain, cache: str
) -> None:
    clone = workspace_clone(tmp_path)
    workspace = tmp_path / "workspace"

    install_dependencies(clone, (other(toolchain),), 60, ())

    (call,) = runs
    assert mounts(call)[workspace / OTHER / cache] == "rw"
    assert not (workspace / "acme" / "widgets" / cache).exists()


def test_the_tests_of_an_issue_on_another_repository_read_its_caches(
    tmp_path: Path, runs: list[list[str]]
) -> None:
    clone = workspace_clone(tmp_path)
    shared = tmp_path / "workspace" / OTHER / ".go-cache"

    environment.run_tests(clone, other(GO_DEFAULTS), "go test ./...", 30)

    (call,) = runs
    assert mounts(call)[shared] == "ro"
    assert variables(call)["GOCACHE"] == str(clone.parent / ".go-build")


def test_a_toolchain_that_names_no_repository_has_no_caches(
    tmp_path: Path, runs: list[list[str]]
) -> None:
    clone = workspace_clone(tmp_path)

    with pytest.raises(ValueError, match=r"go toolchain of folder \. names no"):
        environment.run_tests(clone, replace(GO_DEFAULTS, slug=""), "go test", 30)

    assert runs == []

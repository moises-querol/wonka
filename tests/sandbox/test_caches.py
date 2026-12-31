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
# The writable cache each toolchain's install fills in its issue's folder.
TOOLCHAIN_CACHES = [
    (GO_DEFAULTS, ".go-cache"),
    (RUST_DEFAULTS, ".cargo-cache"),
    (NODE_DEFAULTS, ".npm-cache"),
    (PYTHON_DEFAULTS, ".uv-cache"),
]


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


def writable_caches(arguments: list[str], clone: Path) -> set[Path]:
    """Return the writable folders a call mounts beside the clone, its own caches."""
    return {
        folder
        for folder, mode in mounts(arguments).items()
        if mode == "rw" and folder != clone
    }


def other(toolchain: Toolchain) -> Toolchain:
    return replace(toolchain, slug=OTHER)


def second_issue(clone: Path) -> Path:
    """Create and return the clone of the next issue of the same repository."""
    next_clone = clone.parent.parent / "8" / "repo"
    next_clone.mkdir(parents=True)
    return next_clone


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
    (clone.parent / ".uv-cache" / "python").mkdir(parents=True)

    environment.run_program(clone, toolchain, ["make", "check"], 30)

    (call,) = runs
    writable = [folder for folder, mode in mounts(call).items() if mode == "rw"]
    assert all(folder.is_relative_to(clone.parent) for folder in writable)


@pytest.mark.parametrize(
    ("toolchain", "cache"),
    TOOLCHAIN_CACHES,
    ids=lambda value: value if isinstance(value, str) else value.name,
)
def test_two_issues_install_into_their_own_caches(
    tmp_path: Path, runs: list[list[str]], toolchain: Toolchain, cache: str
) -> None:
    first = workspace_clone(tmp_path)
    second = second_issue(first)

    install_dependencies(first, (toolchain,), 60, ())
    install_dependencies(second, (toolchain,), 60, ())

    first_call, second_call = runs
    for clone, call in ((first, first_call), (second, second_call)):
        caches = writable_caches(call, clone)
        assert clone.parent / cache in caches
        assert all(folder.is_relative_to(clone.parent) for folder in caches)
    assert set(mounts(first_call)).isdisjoint(mounts(second_call))


def test_go_tests_read_their_issues_modules_and_build_into_its_cache(
    tmp_path: Path, runs: list[list[str]]
) -> None:
    first = workspace_clone(tmp_path)
    second = second_issue(first)

    for clone in (first, second):
        environment.run_tests(clone, GO_DEFAULTS, "go test ./...", 30)

    for clone, call in zip((first, second), runs, strict=True):
        cache = clone.parent / ".go-cache"
        build = clone.parent / ".go-build"
        assert mounts(call)[cache] == "ro"
        assert mounts(call)[build] == "rw"
        assert variables(call)["GOMODCACHE"] == str(cache / "mod")
        assert variables(call)["GOCACHE"] == str(build)


def test_the_go_install_fills_the_issues_modules_and_its_build_cache(
    tmp_path: Path, runs: list[list[str]]
) -> None:
    clone = workspace_clone(tmp_path)
    cache = clone.parent / ".go-cache"

    install_dependencies(clone, (GO_DEFAULTS,), 60, ())

    (call,) = runs
    assert mounts(call)[cache] == "rw"
    assert mounts(call)[clone.parent / ".go-build"] == "rw"
    assert (cache / "mod").is_dir()


@pytest.mark.parametrize(
    ("toolchain", "cache"),
    TOOLCHAIN_CACHES,
    ids=lambda value: value if isinstance(value, str) else value.name,
)
def test_an_issue_changing_another_repository_uses_its_own_issues_caches(
    tmp_path: Path, runs: list[list[str]], toolchain: Toolchain, cache: str
) -> None:
    clone = workspace_clone(tmp_path)

    install_dependencies(clone, (other(toolchain),), 60, ())

    (call,) = runs
    assert mounts(call)[clone.parent / cache] == "rw"
    assert not (tmp_path / "workspace" / OTHER / cache).exists()


def test_the_tests_of_an_issue_changing_another_repository_read_its_caches(
    tmp_path: Path, runs: list[list[str]]
) -> None:
    clone = workspace_clone(tmp_path)

    environment.run_tests(clone, other(GO_DEFAULTS), "go test ./...", 30)

    (call,) = runs
    assert mounts(call)[clone.parent / ".go-cache"] == "ro"
    assert variables(call)["GOCACHE"] == str(clone.parent / ".go-build")


def test_a_toolchain_that_names_no_repository_uses_the_issues_caches(
    tmp_path: Path, runs: list[list[str]]
) -> None:
    clone = workspace_clone(tmp_path)

    environment.run_tests(clone, replace(GO_DEFAULTS, slug=""), "go test", 30)

    (call,) = runs
    assert mounts(call)[clone.parent / ".go-cache"] == "ro"

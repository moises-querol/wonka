from __future__ import annotations

import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from helpers import RUST_DEFAULTS, RUST_IMAGE

from wonka import environment
from wonka.environment import install_dependencies
from wonka.sandbox import podman, rust

RUST = replace(RUST_DEFAULTS, image=RUST_IMAGE)
RUST_PATH = "/usr/local/cargo/bin:/usr/local/bin:/usr/bin:/bin"
IMAGE_ENVIRONMENT = [
    "PATH=/usr/local/cargo/bin:/usr/bin",
    "RUSTUP_HOME=/usr/local/rustup",
    "CARGO_HOME=/usr/local/cargo",
    "RUST_VERSION=1.100.0",
]


class FakePodman:
    """Answer `podman image inspect` with an image's variables, and run the rest."""

    def __init__(self, variables: list[str] | None, *, local: bool = True) -> None:
        self.variables = variables
        self.local = local
        self.calls: list[list[str]] = []

    def __call__(self, arguments: list[str], **_: object) -> object:
        self.calls.append(arguments)
        if arguments[1:3] == ["image", "inspect"]:
            if not self.local:
                return subprocess.CompletedProcess(arguments, 125, "", "no image")
            return subprocess.CompletedProcess(
                arguments, 0, json.dumps(self.variables), ""
            )
        if arguments[1] == "pull":
            self.local = True
        return subprocess.CompletedProcess(arguments, 0, "", "")

    def runs(self) -> list[list[str]]:
        return [call for call in self.calls if call[1] == "run"]


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakePodman:
    fake = FakePodman(IMAGE_ENVIRONMENT)
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    return fake


def variables(arguments: list[str]) -> dict[str, str]:
    """Return the variables a `podman run` command passes with `--env`."""
    pairs = [
        arguments[index + 1]
        for index, argument in enumerate(arguments)
        if argument == "--env"
    ]
    return dict(pair.split("=", 1) for pair in pairs)


def volumes(arguments: list[str]) -> list[str]:
    return [
        arguments[index + 1]
        for index, argument in enumerate(arguments)
        if argument == "--volume"
    ]


def clone(tmp_path: Path) -> Path:
    repository = tmp_path / "acme" / "widgets" / "7" / "repo"
    repository.mkdir(parents=True)
    return repository


def test_the_install_fetches_locked_with_the_network_and_the_shared_cargo_home(
    tmp_path: Path, fake: FakePodman
) -> None:
    repository = clone(tmp_path)
    cache = tmp_path / "acme" / "widgets" / ".cargo-cache"

    install_dependencies(repository, (RUST,), 60, ())

    (run,) = fake.runs()
    assert run[-4:] == [RUST_IMAGE, "cargo", "fetch", "--locked"]
    assert "--network=pasta:--no-map-gw,--map-guest-addr,none" in run
    assert f"{cache}:{cache}:rw" in volumes(run)
    assert cache.is_dir()
    passed = variables(run)
    assert passed["CARGO_HOME"] == str(cache)
    assert passed["PATH"] == RUST_PATH
    assert passed["RUSTUP_TOOLCHAIN"] == "1.100.0"
    assert passed["CARGO_BUILD_JOBS"] == "6"
    assert "CARGO_NET_OFFLINE" not in passed


def test_tests_run_offline_on_the_cache_and_the_images_toolchain(
    tmp_path: Path, fake: FakePodman
) -> None:
    repository = clone(tmp_path)
    cache = tmp_path / "acme" / "widgets" / ".cargo-cache"

    environment.run_tests(repository, RUST, "cargo test --workspace --locked", 30)

    (run,) = fake.runs()
    assert run[-5:] == [RUST_IMAGE, "cargo", "test", "--workspace", "--locked"]
    assert "--network=none" in run
    assert f"{cache}:{cache}:ro" in volumes(run)
    passed = variables(run)
    assert {
        name: passed[name]
        for name in (
            "CARGO_HOME",
            "CARGO_NET_OFFLINE",
            "RUSTUP_TOOLCHAIN",
            "CARGO_BUILD_JOBS",
            "PATH",
        )
    } == {
        "CARGO_HOME": str(cache),
        "CARGO_NET_OFFLINE": "true",
        "RUSTUP_TOOLCHAIN": "1.100.0",
        "CARGO_BUILD_JOBS": "6",
        "PATH": RUST_PATH,
    }


def test_a_guideline_command_gets_the_same_offline_cargo_home(
    tmp_path: Path, fake: FakePodman
) -> None:
    repository = clone(tmp_path)
    cache = tmp_path / "acme" / "widgets" / ".cargo-cache"

    environment.run_program(repository, RUST, ["make", "check"], 30)

    (run,) = fake.runs()
    # Code that could write there could have the next install run a program.
    assert f"{cache}:{cache}:ro" in volumes(run)
    assert f"{cache}:{cache}:rw" not in volumes(run)
    passed = variables(run)
    assert passed["CARGO_NET_OFFLINE"] == "true"
    assert passed["RUSTUP_TOOLCHAIN"] == "1.100.0"


def test_an_image_not_here_yet_is_pulled_to_read_its_toolchain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakePodman(IMAGE_ENVIRONMENT, local=False)
    monkeypatch.setattr(subprocess, "run", fake)

    assert rust.image_toolchain(RUST_IMAGE) == "1.100.0"
    assert ["podman", "pull", "--quiet", RUST_IMAGE] in fake.calls


@pytest.mark.parametrize(
    ("listed", "local"), [(["PATH=/usr/bin"], True), (None, False)]
)
def test_an_image_that_names_no_toolchain_leaves_rustup_to_choose(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    listed: list[str] | None,
    local: bool,
) -> None:
    monkeypatch.setattr(subprocess, "run", FakePodman(listed, local=local))

    command = podman._program_command(
        clone(tmp_path), RUST_IMAGE, ["cargo", "test"], 30, toolchain=RUST
    )

    assert "RUSTUP_TOOLCHAIN" not in variables(command)
    assert variables(command)["CARGO_NET_OFFLINE"] == "true"


def test_only_rust_gets_the_cargo_folder_and_jobs() -> None:
    assert podman._sandbox_variables(None, RUST)["PATH"] == RUST_PATH
    assert "CARGO_BUILD_JOBS" not in podman._sandbox_variables(None)
    assert "/usr/local/cargo/bin" not in podman._sandbox_variables(None)["PATH"]


def test_the_probe_of_the_rust_image_falls_back_to_bash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_run(arguments: list[str], **_: Any) -> object:
        if arguments[-3] == "bash":
            return subprocess.CompletedProcess(arguments, 0, "ran\n", "")
        return subprocess.CompletedProcess(arguments, 127, "", "failed to exec pid1")

    monkeypatch.setattr(subprocess, "run", fake_run)

    assert podman.probe(RUST_IMAGE) == (
        "runs with --network=none and cannot reach the network"
    )

"""The Python uv downloads at install, which the offline tests then run on."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from helpers import podman_variables as variables

from wonka import environment
from wonka.environment import install_dependencies
from wonka.sandbox import SandboxError
from wonka.toolchain import NODE_DEFAULTS, PYTHON_DEFAULTS, PYTHON_IMAGE


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A clone in its issue's folder, with the repository's caches beside it."""
    clone = tmp_path / "acme" / "widgets" / "7" / "repo"
    clone.mkdir(parents=True)
    return clone


@pytest.fixture
def podman_calls(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Record each podman call; an install downloads a Python into the cache."""
    calls: list[list[str]] = []

    def fake_run(arguments: list[str], **kwargs: object) -> object:
        calls.append(arguments)
        pythons = variables(arguments).get("UV_PYTHON_INSTALL_DIR")
        if pythons and variables(arguments)["UV_PYTHON_DOWNLOADS"] == "automatic":
            (Path(pythons) / "cpython-3.12.11-linux-x86_64-gnu").mkdir(parents=True)
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(environment.subprocess, "run", fake_run)
    return calls


def volumes(arguments: list[str]) -> list[str]:
    """Return every folder a podman call mounts, as `host:container:mode`."""
    return [
        arguments[i + 1] for i, value in enumerate(arguments) if value == "--volume"
    ]


def test_the_install_may_download_a_python_into_the_shared_uv_cache(
    clone: Path, podman_calls: list[list[str]]
) -> None:
    cache = clone.parent.parent / ".uv-cache"

    install_dependencies(clone, (PYTHON_DEFAULTS,), 60)

    (install,) = podman_calls
    assert install[install.index(PYTHON_IMAGE) + 1 :] == ["uv", "sync", "--frozen"]
    assert variables(install)["UV_PYTHON_DOWNLOADS"] == "automatic"
    assert variables(install)["UV_PYTHON_INSTALL_DIR"] == str(cache / "python")
    assert f"{cache}:{cache}:rw" in volumes(install)


def test_the_tests_run_offline_on_the_downloaded_python_without_changing_it(
    clone: Path, podman_calls: list[list[str]]
) -> None:
    cache = clone.parent.parent / ".uv-cache"
    pythons = cache / "python"

    install_dependencies(clone, (PYTHON_DEFAULTS,), 60)
    environment.run_tests(clone, PYTHON_DEFAULTS, "pytest", 60)
    environment.run_program(clone, PYTHON_DEFAULTS, ["uv", "run", "ruff"], 60)

    _, tests, program = podman_calls
    for call in (tests, program):
        assert "--network=none" in call
        assert variables(call)["UV_PYTHON_DOWNLOADS"] == "never"
        assert variables(call)["UV_PYTHON_INSTALL_DIR"] == str(pythons)
        assert f"{cache}:{cache}:ro" in volumes(call)
        assert not [volume for volume in volumes(call) if ".uv-cache/" in volume]


def test_tests_mount_no_pythons_before_an_install_downloads_one(
    clone: Path, podman_calls: list[list[str]]
) -> None:
    environment.run_tests(clone, PYTHON_DEFAULTS, "pytest", 60)

    (tests,) = podman_calls
    assert variables(tests)["UV_PYTHON_DOWNLOADS"] == "never"
    assert not [volume for volume in volumes(tests) if ".uv-cache" in volume]


def test_node_commands_get_no_uv_variables(
    clone: Path, podman_calls: list[list[str]]
) -> None:
    (clone.parent.parent / ".uv-cache" / "python").mkdir(parents=True)

    environment.run_program(clone, NODE_DEFAULTS, ["npm", "test"], 60)

    (program,) = podman_calls
    assert "UV_PYTHON_INSTALL_DIR" not in variables(program)
    assert not [volume for volume in volumes(program) if ".uv-cache" in volume]


def host_only_fixture(tmp_path: Path) -> Path:
    """A folder outside the workspace, holding a dummy marker file."""
    outside = tmp_path / "host-only-fixture"
    outside.mkdir()
    (outside / "marker.txt").write_text("dummy host-only text\n", encoding="utf-8")
    return outside


def test_a_linked_python_cache_entry_mounts_no_folder_outside_the_workspace(
    tmp_path: Path, clone: Path, podman_calls: list[list[str]]
) -> None:
    workspace = clone.parent.parent
    (workspace / ".uv-cache").mkdir()
    (workspace / ".uv-cache" / "python").symlink_to(host_only_fixture(tmp_path))

    environment.run_tests(clone, PYTHON_DEFAULTS, "pytest", 60)

    (tests,) = podman_calls
    for source in (Path(volume.split(":")[0]) for volume in volumes(tests)):
        assert os.path.realpath(source) == str(source)
        assert source.is_relative_to(workspace)


def test_a_linked_uv_cache_stops_the_command_before_podman_runs(
    tmp_path: Path, clone: Path, podman_calls: list[list[str]]
) -> None:
    outside = host_only_fixture(tmp_path)
    (outside / "python").mkdir()
    (clone.parent.parent / ".uv-cache").symlink_to(outside)

    with pytest.raises(SandboxError, match=r"\.uv-cache"):
        environment.run_tests(clone, PYTHON_DEFAULTS, "pytest", 60)

    assert podman_calls == []

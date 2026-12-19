from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from helpers import (
    GO_DEFAULTS,
    GO_IMAGE,
    NODE_DEFAULTS,
    NODE_IMAGE,
    PYTHON_DEFAULTS,
    SANDBOX_IMAGE,
    configure,
    podman_exits,
)

from wonka import environment
from wonka.environment import install_dependencies
from wonka.sandbox import SandboxError, podman

PYTHON = replace(PYTHON_DEFAULTS, image=SANDBOX_IMAGE)
GO = replace(GO_DEFAULTS, image=SANDBOX_IMAGE)
NODE = replace(NODE_DEFAULTS, image=SANDBOX_IMAGE)
NPM_VARIABLES = [
    ("npm_config_update_notifier", "false"),
    ("npm_config_audit", "false"),
    ("npm_config_fund", "false"),
]


@pytest.fixture
def podman_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_run(arguments: list[str], **kwargs: object) -> object:
        calls.append({"arguments": arguments, **kwargs})
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(environment.subprocess, "run", fake_run)
    return calls


# The container's own HOME, a tmpfs inside it, never a folder of the host.
SANDBOX_HOME = "/tmp"  # noqa: S108
# What a container starts with: the image's own folders, never the host's PATH.
SANDBOX_PATH = "/usr/local/bin:/usr/bin:/bin"
GO_PATH = "/usr/local/go/bin:/go/bin:/usr/local/bin:/usr/bin:/bin"


@pytest.fixture(autouse=True)
def twelve_cpus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: 12)


@pytest.mark.parametrize(
    ("cpus", "workers", "limit"),
    [(12, 2, 6), (12, 1, 12), (12, 4, 3), (2, 2, 2), (None, 2, 2)],
)
def test_a_container_gets_the_hosts_share_per_issue_at_once(
    cpus: int | None, workers: int, limit: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "cpu_count", lambda: cpus)
    configure(f"[serve]\nworkers = {workers}\n")

    assert podman._cpu_limit() == limit


def test_the_cpu_share_comes_from_work_workers() -> None:
    configure("[serve]\nworkers = 3\n")

    token = podman.set_workers(6)
    assert podman._cpu_limit() == 2
    podman.reset_workers(token)

    assert podman._cpu_limit() == 4


def offline_uv(repository: Path) -> list[tuple[str, str]]:
    """Return the uv variables of a Python command after the install."""
    pythons = repository.parent.parent / ".uv-cache" / "python"
    return [("UV_PYTHON_DOWNLOADS", "never"), ("UV_PYTHON_INSTALL_DIR", str(pythons))]


def sandbox_arguments(
    repository: Path,
    *command: str,
    variables: list[tuple[str, str]],
    timeout: int,
    network: bool = False,
    cache: Path | None = None,
    workdir: Path | None = None,
) -> list[str]:
    """Return the whole `podman run` command the sandbox is expected to use."""
    issue = repository.parent
    identity = f"{issue.parent.parent.name}/{issue.parent.name}/{issue.name}"
    arguments = ["podman", "run", "--rm", "--init", "--read-only"]
    arguments += ["--userns=keep-id"]
    arguments.append(
        "--network=pasta:--no-map-gw,--map-guest-addr,none"
        if network
        else "--network=none"
    )
    arguments += [
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        "--memory=4g",
        "--pids-limit=512",
        "--cpus=6",
        "--http-proxy=false",
        f"--timeout={timeout}",
        "--tmpfs",
        SANDBOX_HOME,
        "--label",
        f"io.wonka.issue={identity}",
        "--volume",
        f"{repository}:{repository}:rw",
        "--volume",
        f"{repository / '.git'}:{repository / '.git'}:ro",
        "--workdir",
        str(workdir or repository),
    ]
    if cache is not None:
        arguments += ["--volume", f"{cache}:{cache}:rw"]
    for name, value in variables:
        arguments += ["--env", f"{name}={value}"]
    arguments.append(SANDBOX_IMAGE)
    return [*arguments, *command]


def test_install_dependencies_syncs_in_the_sandbox_with_the_only_network(
    tmp_path: Path,
    podman_calls: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clone = tmp_path / "acme" / "widgets" / "7" / "repo"
    clone.mkdir(parents=True)
    monkeypatch.setenv("GH_TOKEN", "secret")
    cache = tmp_path / "acme" / "widgets" / ".uv-cache"

    install_dependencies(clone, (PYTHON,), 60, ())

    (call,) = podman_calls
    assert call["arguments"] == sandbox_arguments(
        clone,
        "uv",
        "sync",
        "--frozen",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", SANDBOX_PATH),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            ("UV_CACHE_DIR", str(cache)),
            ("UV_PYTHON_DOWNLOADS", "automatic"),
            ("UV_PYTHON_INSTALL_DIR", str(cache / "python")),
        ],
        timeout=60,
        network=True,
        cache=cache,
    )
    assert cache.is_dir()
    assert "env" not in call
    assert all("secret" not in argument for argument in call["arguments"])


def test_go_install_mounts_its_caches_and_sets_their_variables(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    clone = tmp_path / "acme" / "widgets" / "7" / "repo"
    clone.mkdir(parents=True)
    cache = tmp_path / "acme" / "widgets" / ".go-cache"

    install_dependencies(clone, (GO,), 60, ())

    (call,) = podman_calls
    assert call["arguments"] == sandbox_arguments(
        clone,
        "go",
        "mod",
        "download",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", GO_PATH),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            ("GOMODCACHE", str(cache / "mod")),
            ("GOCACHE", str(cache / "build")),
        ],
        timeout=60,
        network=True,
        cache=cache,
    )
    assert (cache / "mod").is_dir()
    assert (cache / "build").is_dir()


def test_modules_run_in_the_sandbox_with_the_clones_own_python(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    (tmp_path / ".venv" / "bin").mkdir(parents=True)

    environment.run_module(tmp_path, PYTHON, ["ruff", "check"], 30)

    (call,) = podman_calls
    assert call["arguments"] == sandbox_arguments(
        tmp_path,
        str(tmp_path / ".venv" / "bin" / "python"),
        "-m",
        "ruff",
        "check",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", f"{tmp_path / '.venv' / 'bin'}:{SANDBOX_PATH}"),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            *offline_uv(tmp_path),
        ],
        timeout=30,
    )
    assert sys.executable not in call["arguments"]


def test_modules_run_with_the_folders_python_since_the_image_has_none(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    environment.run_module(tmp_path, PYTHON, ["pytest"], 30)

    (call,) = podman_calls
    assert call["arguments"] == sandbox_arguments(
        tmp_path,
        str(tmp_path / ".venv" / "bin" / "python"),
        "-m",
        "pytest",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", SANDBOX_PATH),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            *offline_uv(tmp_path),
        ],
        timeout=30,
    )
    assert sys.executable not in call["arguments"]


def test_programs_run_in_the_sandbox_with_the_clones_tools_first(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    (tmp_path / ".venv" / "bin").mkdir(parents=True)

    environment.run_program(tmp_path, PYTHON, ["make", "lint"], 30)

    (call,) = podman_calls
    assert call["arguments"] == sandbox_arguments(
        tmp_path,
        "make",
        "lint",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", f"{tmp_path / '.venv' / 'bin'}:{SANDBOX_PATH}"),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            ("UV_FROZEN", "1"),
            *offline_uv(tmp_path),
        ],
        timeout=30,
    )


def test_go_tests_run_offline_with_the_go_variables(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    clone = tmp_path / "acme" / "widgets" / "7" / "repo"
    clone.mkdir(parents=True)
    cache = tmp_path / "acme" / "widgets" / ".go-cache"

    environment.run_tests(clone, GO, "go test ./...", 30)

    (call,) = podman_calls
    assert call["arguments"] == sandbox_arguments(
        clone,
        "go",
        "test",
        "./...",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", GO_PATH),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            ("UV_FROZEN", "1"),
            ("GOMODCACHE", str(cache / "mod")),
            ("GOCACHE", str(cache / "build")),
            ("GOFLAGS", "-mod=mod"),
            ("GOPROXY", "off"),
            ("GOTOOLCHAIN", "local"),
        ],
        timeout=30,
        cache=cache,
    )


def test_node_install_runs_npm_ci_with_the_shared_npm_cache(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    clone = tmp_path / "acme" / "widgets" / "7" / "repo"
    clone.mkdir(parents=True)
    cache = tmp_path / "acme" / "widgets" / ".npm-cache"

    install_dependencies(clone, (NODE,), 60, ())

    (call,) = podman_calls
    assert call["arguments"] == sandbox_arguments(
        clone,
        "npm",
        "ci",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", SANDBOX_PATH),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            ("npm_config_cache", str(cache)),
            *NPM_VARIABLES,
        ],
        timeout=60,
        network=True,
        cache=cache,
    )
    assert cache.is_dir()


def test_node_tests_run_offline_under_ci_with_the_installed_tools_first(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)

    environment.run_tests(tmp_path, NODE, "npm test", 30)

    (call,) = podman_calls
    assert call["arguments"] == sandbox_arguments(
        tmp_path,
        "npm",
        "test",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", f"{tmp_path / 'node_modules' / '.bin'}:{SANDBOX_PATH}"),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            ("UV_FROZEN", "1"),
            *NPM_VARIABLES,
            ("CI", "true"),
        ],
        timeout=30,
    )


def test_the_probe_runs_node_in_an_image_without_python(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[str] = []

    def run(arguments: list[str], **kwargs: object) -> object:
        commands.append(arguments[-3])
        if arguments[-3] == "python":
            message = "failed to exec pid1: No such file or directory"
            return subprocess.CompletedProcess(arguments, 1, "", message)
        return subprocess.CompletedProcess(arguments, 0, "ran\n", "")

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert podman.probe("node:26") == (
        "runs with --network=none and cannot reach the network"
    )
    assert commands == ["python", "node"]


def test_the_probe_runs_bash_in_an_image_without_python_or_node(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands: list[str] = []

    def run(arguments: list[str], **kwargs: object) -> object:
        commands.append(arguments[-3])
        if arguments[-3] in ("python", "node"):
            message = "failed to exec pid1: No such file or directory"
            return subprocess.CompletedProcess(arguments, 1, "", message)
        return subprocess.CompletedProcess(arguments, 0, "ran\n", "")

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert podman.probe(GO_IMAGE) == (
        "runs with --network=none and cannot reach the network"
    )
    assert commands == ["python", "node", "bash"]


def test_an_image_that_runs_no_probe_names_all_three(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run(arguments: list[str], **kwargs: object) -> object:
        message = "failed to exec pid1: No such file or directory"
        return subprocess.CompletedProcess(arguments, 1, "", message)

    monkeypatch.setattr(environment.subprocess, "run", run)

    with pytest.raises(ValueError, match="none of python, node, and bash"):
        podman.probe("localhost/scratch")


@pytest.mark.parametrize("image", [GO_IMAGE, NODE_IMAGE])
def test_the_built_in_images_name_their_registry_so_doctor_pulls_them(
    monkeypatch: pytest.MonkeyPatch, image: str
) -> None:
    pulled: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> object:
        pulled.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, "", "")

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert podman.pull(image) == f"{image} can be pulled"
    assert pulled == [["podman", "pull", "--quiet", image]]


def test_the_sandbox_paths_include_the_go_toolchain_only_for_go() -> None:
    assert podman._sandbox_variables(None, GO)["PATH"] == GO_PATH
    assert podman._sandbox_variables(None, PYTHON)["PATH"] == SANDBOX_PATH


@pytest.mark.parametrize(
    ("returncode", "stderr"),
    [
        (125, "Error: missing:1: image not known"),
        (1, "ERROR (catatonit:7): failed to exec pid1: No such file or directory"),
    ],
)
def test_podmans_own_failure_is_an_error_not_a_test_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int, stderr: str
) -> None:
    podman_exits(monkeypatch, returncode, stderr)

    with pytest.raises(SandboxError, match=re.escape(stderr)):
        environment.run_pytest(tmp_path, PYTHON, "pytest", 60)


@pytest.mark.parametrize("returncode", [1, 126, 127, 255])
def test_the_codes_own_exit_code_is_its_result_not_a_podman_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    podman_exits(monkeypatch, returncode, "sh: tool: not found")

    result = environment.run_program(tmp_path, PYTHON, ["./check.sh"], 30)

    assert result.returncode == returncode


@pytest.mark.parametrize("returncode", [0, 1, 137, 255])
def test_a_container_stopped_at_its_limit_is_a_timeout_whatever_its_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, returncode: int
) -> None:
    podman_exits(monkeypatch, returncode)
    clock = iter([100.0, 130.0])
    monkeypatch.setattr(podman.time, "monotonic", lambda: next(clock))

    with pytest.raises(subprocess.TimeoutExpired):
        environment.run_pytest(tmp_path, PYTHON, "pytest", 30)


def test_debug_logging_shows_a_container_start_and_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    podman_exits(monkeypatch, 3)
    clock = iter([100.0, 102.5])
    monkeypatch.setattr(podman.time, "monotonic", lambda: next(clock))

    with caplog.at_level(logging.DEBUG, logger="wonka.sandbox.podman"):
        environment.run_module(tmp_path, PYTHON, ["pytest"], 30)

    started, ended = [
        record.getMessage()
        for record in caplog.records
        if "podman" in record.getMessage() or "sandbox:" in record.getMessage()
    ]
    assert started.startswith("$ podman run ")
    assert "--network=none" in started
    assert ended == "sandbox: container ended after 2.5 seconds, exit code 3"


def test_podman_gets_longer_than_the_container_it_stops(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    environment.run_module(tmp_path, PYTHON, ["pytest"], 30)

    (call,) = podman_calls
    assert "--timeout=30" in call["arguments"]
    assert call["timeout"] > 30


def venv_linked_to_the_image(clone: Path, xdist: bool) -> None:
    """Give a clone the `.venv` a sandboxed install leaves, from the host's view."""
    bin_folder = clone / ".venv" / "bin"
    bin_folder.mkdir(parents=True)
    (bin_folder / "python").symlink_to("/nonexistent/image/python3")
    if xdist:
        package = clone / ".venv/lib/python3.12/site-packages/xdist"
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")


@pytest.mark.parametrize("xdist", [True, False])
def test_the_sandboxed_tests_use_xdist_only_when_the_clone_has_it(
    tmp_path: Path, podman_calls: list[dict[str, Any]], xdist: bool
) -> None:
    venv_linked_to_the_image(tmp_path, xdist)

    environment.run_pytest(tmp_path, PYTHON, "pytest", 30)

    (call,) = podman_calls
    assert ("-n" in call["arguments"]) is xdist


@pytest.mark.parametrize(
    "run",
    [
        lambda repository: install_dependencies(repository, (PYTHON,), 60, ()),
        lambda repository: environment.run_module(repository, PYTHON, ["pytest"], 30),
        lambda repository: environment.run_program(
            repository, PYTHON, ["make", "lint"], 30
        ),
    ],
)
def test_a_missing_podman_is_an_error_not_a_test_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run: Callable[[Path], object]
) -> None:
    def missing(arguments: list[str], **kwargs: object) -> None:
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr(environment.subprocess, "run", missing)

    with pytest.raises(SandboxError, match="podman is required"):
        run(tmp_path)


def test_a_folders_toolchain_works_in_its_folder_with_its_tools_first(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    clone = tmp_path / "acme" / "widgets" / "7" / "repo"
    (clone / "web" / "node_modules" / ".bin").mkdir(parents=True)
    (clone / "node_modules" / ".bin").mkdir(parents=True)
    cache = tmp_path / "acme" / "widgets" / ".npm-cache"
    web = replace(NODE, folder="web")

    install_dependencies(clone, (web,), 60, ())
    environment.run_tests(clone, web, "npm test", 30)

    install, test = podman_calls
    tools = f"{clone / 'web' / 'node_modules' / '.bin'}:{SANDBOX_PATH}"
    assert install["arguments"] == sandbox_arguments(
        clone,
        "npm",
        "ci",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", tools),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            ("npm_config_cache", str(cache)),
            *NPM_VARIABLES,
        ],
        timeout=60,
        network=True,
        cache=cache,
        workdir=clone / "web",
    )
    assert test["arguments"] == sandbox_arguments(
        clone,
        "npm",
        "test",
        variables=[
            ("HOME", SANDBOX_HOME),
            ("PATH", tools),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_XDIST_AUTO_NUM_WORKERS", "6"),
            ("UV_FROZEN", "1"),
            *NPM_VARIABLES,
            ("CI", "true"),
        ],
        timeout=30,
        workdir=clone / "web",
    )


def test_a_linked_git_folder_stops_the_command_before_podman_runs(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    clone = tmp_path / "acme" / "widgets" / "7" / "repo"
    clone.mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    (clone / ".git").symlink_to(tmp_path / "outside")

    with pytest.raises(SandboxError, match=r"\.git"):
        environment.run_program(clone, PYTHON, ["make", "lint"], 30)

    assert podman_calls == []


def test_every_container_drops_all_capabilities_and_new_privileges(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    environment.run_module(tmp_path, PYTHON, ["pytest"], 30)
    environment.run_program(tmp_path, GO, ["go", "test", "./..."], 30)
    podman.install(tmp_path, SANDBOX_IMAGE, ["uv", "sync"], PYTHON, 30)

    for call in podman_calls:
        arguments = call["arguments"]
        assert arguments[:2] == ["podman", "run"]
        assert "--cap-drop=all" in arguments
        assert "--security-opt=no-new-privileges" in arguments
        assert not any(argument.startswith("--cap-add") for argument in arguments)


def test_without_a_runtime_setting_podman_picks_its_own(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    environment.run_module(tmp_path, PYTHON, ["pytest"], 30)

    (call,) = podman_calls
    assert not any(argument.startswith("--runtime") for argument in call["arguments"])


def test_the_runtime_setting_runs_every_container_under_that_runtime(
    tmp_path: Path, podman_calls: list[dict[str, Any]]
) -> None:
    configure('[sandbox]\nruntime = "runsc"\n')

    environment.run_module(tmp_path, PYTHON, ["pytest"], 30)
    podman.install(tmp_path, SANDBOX_IMAGE, ["uv", "sync"], PYTHON, 30)

    for call in podman_calls:
        assert call["arguments"][:3] == ["podman", "--runtime=runsc", "run"]


def test_the_runtime_check_reports_what_podman_runs_containers_with(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[str]] = []

    def info(arguments: list[str], **kwargs: object) -> object:
        calls.append(arguments)
        listed = (
            '{"name":"runsc","path":"/usr/local/bin/runsc",'
            '"version":"runsc version release-20261101.0\\nspec: 1.1.0"}'
        )
        return subprocess.CompletedProcess(arguments, 0, listed, "")

    monkeypatch.setattr(environment.subprocess, "run", info)

    assert podman.check_runtime("runsc") == (
        "containers run under /usr/local/bin/runsc, runsc version release-20261101.0"
    )
    assert calls == [
        [
            "podman",
            "--runtime=runsc",
            "info",
            "--format",
            "{{json .Host.OCIRuntime}}",
        ]
    ]


def test_a_runtime_podman_cannot_find_fails_with_podmans_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        environment.subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(
            arguments,
            125,
            "",
            'Error: default OCI runtime "runsc" not found: invalid argument\n',
        ),
    )

    with pytest.raises(
        ValueError, match='podman cannot use the runtime "runsc": Error'
    ):
        podman.check_runtime("runsc")

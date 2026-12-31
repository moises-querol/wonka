"""Running a clone's code in one disposable rootless Podman container per command.

Each container has no network, except for the install, which reaches the
internet, or only the operator's proxy when `[sandbox] install_proxy` is set,
but not the host through a mapped address; it sees only the clone, with its
`.git` read-only, and starts with only a short allowlist of variables, no
capabilities, and no way to gain privileges.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from wonka import confined
from wonka.config import proxy_host_and_port
from wonka.git import IssueReference
from wonka.output import print_warning
from wonka.sandbox import output
from wonka.sandbox.caches import (
    Caches,
    command_caches,
    install_caches,
    is_go,
    is_rust,
    uv_pythons,
)
from wonka.sandbox.rust import image_toolchain
from wonka.settings import (
    sandbox_install_proxy,
    sandbox_runtime,
    serve_workers,
    workspace_root,
    workspace_store,
)
from wonka.toolchain import Toolchain

logger = logging.getLogger(__name__)
# The label every container that runs a clone's code carries, so a killed run
# or a reboot leaves containers Wonka can find and remove again.
ISSUE_LABEL = "io.wonka.issue"
_ERROR_TAIL_CHARS = 2000
_PULL_TIMEOUT_SECONDS = 600
# The install downloads packages without pasta mapping the gateway or Podman's
# guest address, 169.254.1.2, to the host, so neither reaches its services.
_INSTALL_NETWORK = "--network=pasta:--no-map-gw,--map-guest-addr,none"
# The install network once `[sandbox] install_proxy` names a proxy: the same,
# and the proxy's host and port are the install's only destination, with no
# UDP, so private, link-local, and metadata addresses of IPv4 and IPv6 alike
# stay out of reach even for a script that ignores the proxy variables.
_PROXY_NETWORK_OPTIONS = (
    "--no-map-gw",
    "--map-guest-addr,none",
    "--tcp-ports,{host}:{port}",
    "--udp-ports,none",
)
# What one container may use, so a runaway test cannot take the whole machine.
_SANDBOX_LIMITS = ("--memory=4g", "--pids-limit=512")
# No container needs a capability: with --userns=keep-id every command runs as
# the host user's own uid, never as root, installs and the init process too,
# and nothing it runs may gain privileges through a setuid file.
_PRIVILEGES = ("--cap-drop=all", "--security-opt=no-new-privileges")
_MIN_CPUS = 2
# The issues a command acts on at once, when it is not `serve`.
_workers: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "workers", default=None
)
# The image's own folders; the host's PATH never reaches the container.
_SANDBOX_PATHS = ("/usr/local/bin", "/usr/bin", "/bin")
# The official Go image keeps its toolchain and installed tools here.
_GO_PATHS = ("/usr/local/go/bin", "/go/bin")
# The official Rust image keeps cargo, rustc, and rustup's proxies here, in the
# cargo home its own variables name, which a shared one replaces.
_RUST_PATHS = ("/usr/local/cargo/bin",)
# The container's own HOME, a tmpfs inside it, never a folder of the host.
_SANDBOX_HOME = "/tmp"  # noqa: S108
# Podman's exit code when it cannot run a container at all, such as a missing
# image, which would otherwise read as the exit code of the code under test.
_PODMAN_ERROR_EXIT_CODE = 125
# The same for a command the container could not start: `--init` reports it with
# exit code 1, so only its own message tells it from the code under test failing.
_COMMAND_NOT_STARTED_MESSAGE = "failed to exec pid1"
# How much longer than a container's own limit Wonka waits for podman to return.
_PODMAN_GRACE_SECONDS = 30
_PROBE_TIMEOUT_SECONDS = 60
_PROBE_RAN = "ran"
# Prints once it runs, then exits 0 only when the network is out of reach.
_PROBE_SCRIPT = (
    "import socket\n"
    "print('ran')\n"
    "try:\n"
    "    socket.create_connection(('1.1.1.1', 443), timeout=5)\n"
    "except OSError:\n"
    "    raise SystemExit(0)\n"
    "raise SystemExit(1)\n"
)
# The same probe for images, such as the official Node one, that have no python.
_NODE_PROBE_SCRIPT = (
    "const socket = require('net').connect(443, '1.1.1.1', () => process.exit(1));\n"
    "console.log('ran');\n"
    "socket.on('error', () => process.exit(0));\n"
    "socket.setTimeout(5000, () => process.exit(0));\n"
)
# The same probe with bash's /dev/tcp, for images such as Go's that have neither.
_BASH_PROBE_SCRIPT = (
    "echo ran; timeout 5 bash -c 'exec 3<>/dev/tcp/1.1.1.1/443' && exit 1; exit 0"
)
# Each probe in turn, until one the image can run.
_PROBES = (
    ["python", "-c", _PROBE_SCRIPT],
    ["node", "-e", _NODE_PROBE_SCRIPT],
    ["bash", "-c", _BASH_PROBE_SCRIPT],
)


class SandboxError(ValueError):
    """Podman could not run a command, so it says nothing about the code.

    It stops the run: an agent cannot fix it, unlike a refused tool call.
    """


def set_workers(workers: int) -> contextvars.Token[int | None]:
    """Have each container take the host's share for `workers` issues at once."""
    return _workers.set(workers)


def reset_workers(token: contextvars.Token[int | None]) -> None:
    """Go back to the CPU share of `[serve]` `workers`, as before `set_workers`."""
    _workers.reset(token)


def _cpu_limit() -> int:
    """Return the CPUs of one container: the host's share per issue at once."""
    workers = _workers.get() or serve_workers()
    return max(_MIN_CPUS, (os.cpu_count() or _MIN_CPUS) // workers)


def _directory(repository: Path, toolchain: Toolchain | None) -> Path:
    """Return the folder of the clone a toolchain's commands run in."""
    return repository if toolchain is None else toolchain.directory(repository)


def _sandbox_variables(
    repository: Path | None, toolchain: Toolchain | None = None
) -> dict[str, str]:
    """Return every variable a container starts with, and nothing else.

    The host's PATH and credentials stay out; the tools of the toolchain's
    folder, when it has an environment or installed Node packages, come before
    the image's, and a Go or Rust image's own folders are added so `go` or
    `cargo` is found.
    """
    paths = [
        *(_GO_PATHS if is_go(toolchain) else ()),
        *(_RUST_PATHS if is_rust(toolchain) else ()),
        *_SANDBOX_PATHS,
    ]
    if repository is not None:
        directory = _directory(repository, toolchain)
        for tools in (
            directory / "node_modules" / ".bin",
            directory / ".venv" / "bin",
        ):
            if tools.is_dir():
                paths.insert(0, str(tools))
    variables = {
        "HOME": _SANDBOX_HOME,
        "PATH": os.pathsep.join(paths),
        "PYTHONDONTWRITEBYTECODE": "1",
        # `--cpus` does not change how many CPUs the container sees, so `-n auto`
        # would otherwise start a worker for every CPU of the host.
        "PYTEST_XDIST_AUTO_NUM_WORKERS": str(_cpu_limit()),
    }
    if is_rust(toolchain):
        # The same holds for cargo's jobs, each of which takes its own memory.
        variables["CARGO_BUILD_JOBS"] = str(_cpu_limit())
    return variables


def _rust_variables(image: str) -> dict[str, str]:
    """Return the variable that keeps rustup on the image's own toolchain."""
    toolchain = image_toolchain(image)
    return {"RUSTUP_TOOLCHAIN": toolchain} if toolchain else {}


def _issue_identity(repository: Path) -> str:
    """Return the `owner/repository/number` of the issue folder holding the clone."""
    issue = repository.parent
    return f"{issue.parent.parent.name}/{issue.parent.name}/{issue.name}"


def _mount_source(root: Path, source: Path) -> str:
    """Return a mount's source once no folder on its way from `root` is a link.

    A clone sits in its repository's folder, which holds its issues, and a
    cache in the workspace. No container can replace a folder on the way: only
    the clones and caches themselves are mounted, and a clone's `.git` is a
    mount inside it. What lies under a source, links included, the container
    resolves among its own mounts, never on the host.
    """
    try:
        confined.check_folder(root, source)
    except confined.UnsafePathError as error:
        raise SandboxError(f"Refusing to mount {source}: {error}.") from error
    return str(source)


def _podman(runtime: str | None) -> list[str]:
    """Return podman with an OCI runtime, or with podman's own when None."""
    return ["podman", f"--runtime={runtime}"] if runtime else ["podman"]


def _install_network(proxy: str | None) -> str:
    """Return the `--network` flag of an install, narrowed to `proxy` when set.

    Raises SandboxError when `proxy` names no host and port, which the config
    file refuses, so an install never runs with a network that was not asked
    for.
    """
    if proxy is None:
        return _INSTALL_NETWORK
    address = proxy_host_and_port(proxy)
    if address is None:
        raise SandboxError(
            f"[sandbox] install_proxy must name a host and a port, not {proxy!r}."
        )
    host, port = address
    options = ",".join(
        option.format(host=host, port=port) for option in _PROXY_NETWORK_OPTIONS
    )
    return f"--network=pasta:{options}"


def _proxy_variables(proxy: str | None) -> dict[str, str]:
    """Return the variables that send an install's downloads through `proxy`.

    Every package manager of the repository's toolchain reads one of them, so
    none fetches anything without the proxy, and `NO_PROXY` is empty because
    nothing is reachable but the proxy itself.
    """
    if proxy is None:
        return {}
    return {
        "HTTP_PROXY": proxy,
        "HTTPS_PROXY": proxy,
        "ALL_PROXY": proxy,
        "NO_PROXY": "",
    }


def _proxy_option_names() -> tuple[str, ...]:
    """Return the pasta options `_PROXY_NETWORK_OPTIONS` uses, without values."""
    return tuple(option.partition(",")[0] for option in _PROXY_NETWORK_OPTIONS)


def _run_pasta(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    """Run a pasta command, raising SandboxError when pasta is not installed."""
    try:
        return _podman_control(arguments, _PROBE_TIMEOUT_SECONDS)
    except FileNotFoundError as error:
        raise SandboxError(
            "pasta is required to keep an install's network to [sandbox] "
            "install_proxy: install passt."
        ) from error


def check_install_proxy(proxy: str) -> str:
    """Return what `wonka doctor` reports of an install kept to `proxy` alone.

    Raises SandboxError, with pasta's reason, when pasta is missing or knows
    none of the options that keep the install's network to the proxy, so the
    install stops instead of running with a wider network.
    """
    version = _run_pasta(["pasta", "--version"])
    if version.returncode:
        raise SandboxError(
            f"pasta --version failed: {version.stderr[-_ERROR_TAIL_CHARS:].strip()}"
        )
    help = _run_pasta(["pasta", "--help"])
    # Some versions exit with an error after printing their help, so only the
    # options it lists matter.
    listed = f"{help.stdout}{help.stderr}"
    unknown = [name for name in _proxy_option_names() if name not in listed]
    if unknown:
        raise SandboxError(
            f"pasta cannot keep an install's network to [sandbox] install_proxy "
            f"{proxy!r}: it knows no {', '.join(unknown)}. Install a newer passt."
        )
    found = version.stdout.strip().splitlines()[0]
    return f"installs reach only {proxy}, through pasta {found}"


def check_runtime(runtime: str) -> str:
    """Return what `wonka doctor` reports of the runtime podman would run with.

    Raises ValueError, with podman's reason, when podman cannot use it.
    """
    result = _podman_control(
        [*_podman(runtime), "info", "--format", "{{json .Host.OCIRuntime}}"],
        _PROBE_TIMEOUT_SECONDS,
    )
    if result.returncode:
        raise ValueError(
            f'podman cannot use the runtime "{runtime}": '
            f"{result.stderr[-_ERROR_TAIL_CHARS:].strip()}"
        )
    try:
        found = json.loads(result.stdout)
    except json.JSONDecodeError:
        found = None
    if not isinstance(found, dict):
        raise ValueError(f'podman info printed no runtime for "{runtime}"')
    version = str(found.get("version") or "unknown version").splitlines()[0]
    return f"containers run under {found.get('path') or runtime}, {version}"


def _sandbox_command(
    image: str,
    command: list[str],
    variables: Mapping[str, str],
    *,
    timeout: int,
    repository: Path | None = None,
    network: bool = False,
    caches: Caches | None = None,
    overlay: bool = False,
    workdir: Path | None = None,
) -> list[str]:
    """Return the whole podman command that runs one disposable container.

    The clone is mounted at its host path, writable, and its `.git` above that
    path again read-only, so the code under test cannot rewrite its history.
    The command runs in `workdir`, a folder of the clone, or at its root.
    Podman itself stops the container at `timeout`, whatever happens to Wonka,
    and keeps the host's proxy variables, which it would pass on, out of it.
    A container that runs a clone's code carries the issue's label. With
    `overlay`, what the container writes to the clone is lost when it exits.
    `caches` are mounted at their host paths too, as each says.
    """
    arguments = [
        *_podman(sandbox_runtime()),
        "run",
        "--rm",
        "--init",
        "--read-only",
        "--userns=keep-id",
        _install_network(sandbox_install_proxy()) if network else "--network=none",
        *_PRIVILEGES,
        *_SANDBOX_LIMITS,
        f"--cpus={_cpu_limit()}",
        "--http-proxy=false",
        f"--timeout={timeout}",
        "--tmpfs",
        _SANDBOX_HOME,
    ]
    if repository is not None:
        clone = _mount_source(repository.parent.parent, repository)
        git = _mount_source(repository.parent.parent, repository / ".git")
        arguments += [
            "--label",
            f"{ISSUE_LABEL}={_issue_identity(repository)}",
            "--volume",
            f"{clone}:{clone}:{'O' if overlay else 'rw'}",
            "--volume",
            f"{git}:{git}:ro",
            "--workdir",
            str(workdir or repository),
        ]
        mounts = caches or Caches({})
        for mode, folders in (("rw", mounts.writable), ("ro", mounts.readonly)):
            for folder in folders:
                source = _mount_source(workspace_root(), folder)
                arguments += ["--volume", f"{source}:{source}:{mode}"]
    for name, value in variables.items():
        arguments += ["--env", f"{name}={value}"]
    return [*arguments, image, *command]


def _podman_run(
    arguments: list[str], image: str, timeout: int
) -> subprocess.CompletedProcess[str]:
    """Run podman, raising SandboxError for podman's own failures.

    A container stopped at `timeout` raises `subprocess.TimeoutExpired`, as a
    process on the host does. Podman inherits the host environment it needs for
    rootless storage; the container itself only gets the variables passed with
    `--env`.
    """
    logger.debug("$ %s", shlex.join(arguments))
    started = time.monotonic()
    try:
        result = output.run(arguments, timeout + _PODMAN_GRACE_SECONDS)
    except subprocess.TimeoutExpired:
        logger.debug("sandbox: podman did not return after %d seconds", timeout)
        raise
    except FileNotFoundError as error:
        raise SandboxError(
            "podman is required to run the repository's code in its toolchain's "
            "image: install podman and passt."
        ) from error
    elapsed = time.monotonic() - started
    logger.debug(
        "sandbox: container ended after %.1f seconds, exit code %d",
        elapsed,
        result.returncode,
    )
    # The exit code of a container stopped at `--timeout` differs by version.
    if elapsed >= timeout:
        raise subprocess.TimeoutExpired(
            arguments, timeout, output=result.stdout, stderr=result.stderr
        )
    if _podman_failed(result):
        raise _image_error(image, result.stderr[-_ERROR_TAIL_CHARS:].strip())
    return result


def _image_error(image: str, detail: str = "") -> SandboxError:
    """Return the error of an image podman could not run, with what it said if any."""
    problem = f": {detail}" if detail else ""
    return SandboxError(
        f"podman could not run the image {image!r}{problem}. Check that "
        "the image is present locally or can be pulled, and holds the tools "
        "the repository needs."
    )


def _podman_failed(result: subprocess.CompletedProcess[str]) -> bool:
    """Whether podman, not the code in the container, gave this exit code."""
    return result.returncode == _PODMAN_ERROR_EXIT_CODE or (
        result.returncode != 0 and _COMMAND_NOT_STARTED_MESSAGE in result.stderr
    )


def probe(image: str) -> str:
    """Check that a container of the image runs and cannot reach the network.

    Returns what `wonka doctor` reports; raises ValueError when the image
    cannot be started or, worse, still reaches the network. An image without
    python, such as the official Node one, is probed with node, and one with
    neither, such as the official Go one, with bash.
    """
    failure = ""
    for command in _PROBES:
        try:
            result = _run_probe(image, command)
        except SandboxError as error:
            # Podman reports a command the image lacks as its own failure; a
            # missing podman or image ends the probe here.
            if _COMMAND_NOT_STARTED_MESSAGE not in str(error):
                raise
            failure = str(error)
            continue
        if _PROBE_RAN in result.stdout:
            break
        failure = result.stderr[-_ERROR_TAIL_CHARS:]
    else:
        raise ValueError(
            "the image could run none of python, node, and bash to test its "
            f"network: {failure}"
        )
    if result.returncode:
        raise ValueError(
            "the image reached the network although it ran with "
            "--network=none, so it does not keep the repository's code offline"
        )
    return "runs with --network=none and cannot reach the network"


def _run_probe(image: str, command: list[str]) -> subprocess.CompletedProcess[str]:
    """Run one probe command offline in the image."""
    arguments = _sandbox_command(
        image, command, _sandbox_variables(None), timeout=_PROBE_TIMEOUT_SECONDS
    )
    return _podman_run(arguments, image, _PROBE_TIMEOUT_SECONDS)


def pull(image: str) -> str:
    """Pull the image from its registry, so a copy here cannot hide a lost access.

    Returns what `wonka doctor` reports; raises ValueError when the registry
    refuses it. A name without a registry, such as `localhost/wonka-python`,
    has nowhere to be pulled from.
    """
    first, separator, _ = image.partition("/")
    if not separator or not {".", ":"} & set(first):
        return f"{image} names no registry, so only this machine can use it"
    result = _podman_control(
        ["podman", "pull", "--quiet", image], _PULL_TIMEOUT_SECONDS
    )
    if result.returncode:
        raise ValueError(
            f"podman could not pull {image}: "
            f"{result.stderr[-_ERROR_TAIL_CHARS:].strip()}"
        )
    return f"{image} can be pulled"


def _install_command(
    repository: Path,
    image: str,
    command: list[str],
    timeout: int,
    toolchain: Toolchain,
) -> list[str]:
    """Return the podman command of an install: the only one with a network.

    The caches are those of the repository whose code it installs, so the
    issues that run its code reuse them, and need no folder of the host's
    home. A Go install fills the module cache its offline tests then read; a
    Python install may download the interpreter the repository asks for into
    the uv cache. With `[sandbox] install_proxy` set, the install reaches only
    that proxy, and its downloads carry the proxy variables.
    """
    caches = install_caches(repository, toolchain)
    variables = {**_proxy_variables(sandbox_install_proxy()), **caches.variables}
    if is_rust(toolchain):
        variables |= _rust_variables(image)
    return _sandbox_command(
        image,
        command,
        _sandbox_variables(repository, toolchain) | variables,
        timeout=timeout,
        repository=repository,
        network=True,
        caches=caches,
        workdir=_directory(repository, toolchain),
    )


def _stop_unless_proxy_can_be_enforced() -> None:
    """Stop before an install whose proxy pasta cannot keep it to."""
    proxy = sandbox_install_proxy()
    if proxy is not None:
        check_install_proxy(proxy)


def install(
    repository: Path,
    image: str,
    command: list[str],
    toolchain: Toolchain,
    timeout: int,
) -> subprocess.CompletedProcess[str]:
    """Run the toolchain's install command: the only command with a network."""
    _stop_unless_proxy_can_be_enforced()
    arguments = _install_command(repository, image, command, timeout, toolchain)
    return _podman_run(arguments, image, timeout)


def run_module(
    repository: Path,
    image: str,
    arguments: list[str],
    timeout: int,
    toolchain: Toolchain,
) -> subprocess.CompletedProcess[str]:
    """Run a Python module in the image, with the folder's own python.

    The image may have no Python of its own, so the install's virtual
    environment always runs it: its `python` links to the interpreter uv
    downloaded into the cache, which the container mounts.
    """
    directory = _directory(repository, toolchain)
    python = directory / ".venv" / "bin" / "python"
    pythons = uv_pythons(toolchain)
    command = _sandbox_command(
        image,
        [str(python), "-m", *arguments],
        _sandbox_variables(repository, toolchain) | pythons.variables,
        timeout=timeout,
        repository=repository,
        caches=pythons,
        workdir=directory,
    )
    return _podman_run(command, image, timeout)


def _program_command(
    repository: Path,
    image: str,
    arguments: list[str],
    timeout: int,
    *,
    toolchain: Toolchain,
    variables: Mapping[str, str] | None = None,
    overlay: bool = False,
) -> list[str]:
    """Return the podman command of a program, the clone's tools first.

    It gets the shared caches of its toolchain read-only, as
    `command_caches` says, and a Rust one runs on the image's own toolchain.
    """
    caches = command_caches(repository, toolchain)
    environment = (
        _sandbox_variables(repository, toolchain)
        | {"UV_FROZEN": "1"}
        | caches.variables
    )
    if is_rust(toolchain):
        environment |= _rust_variables(image)
    if variables:
        environment |= dict(variables)
    return _sandbox_command(
        image,
        arguments,
        environment,
        timeout=timeout,
        repository=repository,
        caches=caches,
        overlay=overlay,
        workdir=_directory(repository, toolchain),
    )


def run_program(
    repository: Path,
    image: str,
    arguments: list[str],
    timeout: int,
    *,
    toolchain: Toolchain,
    variables: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a program in the image, with the clone's tools first, as
    `_program_command` says."""
    command = _program_command(
        repository,
        image,
        arguments,
        timeout,
        toolchain=toolchain,
        variables=variables,
    )
    return _podman_run(command, image, timeout)


def attach(
    repository: Path,
    image: str,
    command: list[str],
    *,
    install: bool,
    write: bool,
    timeout: int,
    toolchain: Toolchain,
) -> int:
    """Run a command in the image on this terminal; return its exit code.

    The container is the one an install or a guideline command gets, with the
    toolchain's caches and paths, except that only an install or `write`
    changes the clone. Its output goes straight to the terminal, so podman's
    own errors need no repeating.
    """
    if install:
        _stop_unless_proxy_can_be_enforced()
        arguments = _install_command(repository, image, command, timeout, toolchain)
    else:
        arguments = _program_command(
            repository,
            image,
            command,
            timeout,
            toolchain=toolchain,
            overlay=not write,
        )
    # Podman passes its input on only with `-i`, so a piped script reaches the shell.
    terminal = sys.stdin.isatty() and sys.stdout.isatty()
    after_run = arguments.index("run") + 1
    arguments[after_run:after_run] = ["-it"] if terminal else ["-i"]
    logger.debug("$ %s", shlex.join(arguments))
    started = time.monotonic()
    try:
        result = subprocess.run(arguments, check=False)  # noqa: S603
    except FileNotFoundError as error:
        raise SandboxError("podman is required to open the sandbox.") from error
    # The exit code of a container stopped at `--timeout` differs by version.
    if time.monotonic() - started >= timeout:
        raise SandboxError(f"The container was stopped after {timeout} seconds.")
    if result.returncode == _PODMAN_ERROR_EXIT_CODE:
        raise _image_error(image)
    return result.returncode


def has_xdist(directory: Path) -> bool:
    """Whether a folder's environment has pytest-xdist, as seen from the host.

    The clone's `python` may link to an interpreter of the image, which the
    host lacks, and Wonka's own interpreter never runs the tests.
    """
    environment = directory / ".venv"
    return any(environment.glob("lib/python*/site-packages/xdist/__init__.py"))


def _podman_control(
    arguments: list[str], timeout: int | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a podman command that starts no container, such as a listing."""
    logger.debug("$ %s", shlex.join(arguments))
    return output.run(arguments, timeout)


@dataclass(frozen=True)
class ListedContainer:
    """One container `podman ps` lists; `issue` is None without Wonka's label."""

    identifier: str
    image: str
    state: str
    issue: str | None


def _listed_container(entry: object) -> ListedContainer | None:
    """Return a listing's entry as a container, or None when it is not one."""
    if not isinstance(entry, dict):
        return None
    labels = entry.get("Labels")
    issue = labels.get(ISSUE_LABEL) if isinstance(labels, dict) else None
    return ListedContainer(
        identifier=str(entry.get("Id")),
        image=str(entry.get("Image") or ""),
        state=str(entry.get("State") or "unknown"),
        issue=str(issue) if issue else None,
    )


def list_containers() -> list[ListedContainer]:
    """Return every container of this user, running or not.

    Raises SandboxError when podman cannot be asked, fails, or prints no
    listing, so that "none" is only ever what podman itself said.
    """
    arguments = ["podman", "ps", "-a", "--format", "json"]
    try:
        result = _podman_control(arguments)
    except OSError as error:
        raise SandboxError(f"podman could not be run: {error}") from error
    if result.returncode:
        raise SandboxError(f"podman ps failed: {result.stderr.strip()}")
    try:
        listed = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise SandboxError("podman ps printed no JSON listing") from error
    if not isinstance(listed, list):
        raise SandboxError("podman ps printed no JSON listing")
    return [found for entry in listed if (found := _listed_container(entry))]


def local_images() -> list[str]:
    """Return every image on this machine as `<registry>/<repository>:<tag>`.

    An image with no name is left out.

    Raises SandboxError when podman cannot be asked, fails, or prints no listing.
    """
    arguments = ["podman", "images", "--format", "json"]
    try:
        result = _podman_control(arguments)
    except OSError as error:
        raise SandboxError(f"podman could not be run: {error}") from error
    if result.returncode:
        raise SandboxError(f"podman images failed: {result.stderr.strip()}")
    try:
        listed = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise SandboxError("podman images printed no JSON listing") from error
    if not isinstance(listed, list):
        raise SandboxError("podman images printed no JSON listing")
    return [
        str(name)
        for entry in listed
        if isinstance(entry, dict)
        for name in entry.get("Names") or ()
    ]


def labelled_containers() -> list[tuple[str, str]]:
    """Return each container that carries Wonka's label, as `(id, issue)`.

    A command starting up goes on without them when podman cannot list any.
    """
    try:
        listed = list_containers()
    except SandboxError as error:
        logger.debug("leftover containers: %s", error)
        return []
    return [(found.identifier, found.issue) for found in listed if found.issue]


def _tagged(image: str) -> str:
    """Return an image name with the tag podman assumes when it has none."""
    return image if ":" in image.rsplit("/", 1)[-1] else f"{image}:latest"


def runs_image(found: ListedContainer, image: str) -> bool:
    """Whether a listed container runs an image, named with or without its registry."""
    listed, wanted = _tagged(found.image), _tagged(image)
    return listed == wanted or listed.endswith(f"/{wanted}")


def _labelled_issue(identity: str) -> IssueReference | None:
    """Return the issue a label names, or None when it names none."""
    try:
        owner, repository, number = identity.split("/")
    except ValueError:
        return None
    if not number.isdigit():
        return None
    return IssueReference(owner, repository, int(number))


def issue_in_use(identity: str) -> bool:
    """Whether a process holds the issue a label names."""
    issue = _labelled_issue(identity)
    return issue is not None and workspace_store().held(issue)


def _remove_container(identifier: str) -> bool:
    """Remove one container; return whether podman did."""
    failure: str | None = None
    try:
        result = _podman_control(["podman", "rm", "-f", identifier])
        if result.returncode:
            failure = result.stderr.strip()
    except OSError as error:
        failure = str(error)
    if failure is not None:
        print_warning(f"Could not remove the container {identifier}: {failure}")
        return False
    return True


def remove_leftover_containers() -> int:
    """Remove the labelled containers whose issue no running process holds.

    `--rm` only removes a container when podman stops it, so a killed run or a
    reboot leaves containers behind. One whose issue another process holds may
    be in use, so it stays.
    """
    removed = 0
    for identifier, identity in labelled_containers():
        if issue_in_use(identity):
            continue
        if not _remove_container(identifier):
            continue
        print(f"Removed leftover container {identifier} of issue {identity}")
        removed += 1
    return removed

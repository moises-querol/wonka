"""The network of an install with `[sandbox] install_proxy`, on real Podman.

Marked slow, so `make test-slow` runs it and the suite leaves it out: it starts
real containers, and it needs rootless Podman, passt, and the shipped Python
image on the machine. It starts two local endpoints, one standing in for the
operator's proxy, and asks a container under the install's network which
destinations it reaches. Each failure names the podman and pasta it ran.
"""

from __future__ import annotations

import shutil
import socket
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from helpers import PYTHON_DEFAULTS, configure, workspace_clone

from wonka.sandbox import podman

pytestmark = pytest.mark.slow

# Every destination the container probes, in the order the script reports them.
_PROXY = "proxy"
_OTHER = "other"
_METADATA = "metadata"
# The cloud metadata service answers here, on a link-local address an install
# must never reach.
_METADATA_ADDRESS = "169.254.169.254"
_METADATA_PORT = 80
# TEST-NET-1 routes nowhere: a UDP connect to it sends no packet, and only
# names the address the container reaches this host by.
_UNROUTED_ADDRESS = "192.0.2.1"
_UNROUTED_PORT = 9
# How long one probe of the script waits for a destination.
_CONNECT_TIMEOUT_SECONDS = 5
# The install's own limit, which three probes of a few seconds each fit in.
_INSTALL_TIMEOUT_SECONDS = 60
_REQUIRED_TOOLS = ("podman", "pasta")
# The script reports one line per destination, `name reachable` or
# `name unreachable`, so the test reads the outcome of each probe.
_PROBE_TEMPLATE = """probe() {
  if timeout {timeout} bash -c "exec 3<>/dev/tcp/$1/$2" 2>/dev/null; then
    echo "$3 reachable"
  else
    echo "$3 unreachable"
  fi
}
probe {host} {proxy} {proxy_name}
probe {host} {other} {other_name}
probe {metadata} {metadata_port} {metadata_name}
"""


def _unavailable() -> str | None:
    """Return why this machine cannot run the test, or None when it can."""
    for tool in _REQUIRED_TOOLS:
        if shutil.which(tool) is None:
            return f"{tool} is not installed"
    info = subprocess.run(
        ["podman", "info", "--format", "{{.Host.Security.Rootless}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if info.returncode or info.stdout.strip() != "true":
        return "podman is not running as rootless"
    image = PYTHON_DEFAULTS.image
    present = subprocess.run(
        ["podman", "image", "exists", image],
        capture_output=True,
        text=True,
        check=False,
    )
    if present.returncode:
        return f"{image} is not present on this machine"
    return None


def _version(command: list[str]) -> str:
    """Return the first line a tool prints of its version."""
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    printed = (result.stdout or result.stderr).strip()
    return printed.splitlines()[0] if printed else "an unknown version"


def _host_address() -> str:
    """Return the address of this host that a container reaches it by."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((_UNROUTED_ADDRESS, _UNROUTED_PORT))
        return probe.getsockname()[0]


def _accept(server: socket.socket) -> None:
    """Close every connection to `server`, so each probe ends at once."""
    while True:
        try:
            connection, _ = server.accept()
        except OSError:
            return
        connection.close()


@contextmanager
def _listening(host: str) -> Iterator[int]:
    """Listen on `host` and yield the port, until the block ends."""
    server = socket.create_server((host, 0))
    threading.Thread(target=_accept, args=(server,), daemon=True).start()
    try:
        yield server.getsockname()[1]
    finally:
        server.close()


def _probe_script(host: str, proxy_port: int, other_port: int) -> str:
    """Return the script that says which destinations the container reaches."""
    return _PROBE_TEMPLATE.format(
        timeout=_CONNECT_TIMEOUT_SECONDS,
        host=host,
        proxy=proxy_port,
        other=other_port,
        metadata=_METADATA_ADDRESS,
        metadata_port=_METADATA_PORT,
        proxy_name=_PROXY,
        other_name=_OTHER,
        metadata_name=_METADATA,
    )


def _outcomes(printed: str) -> dict[str, str]:
    """Return what the script found of each destination it probed."""
    outcomes: dict[str, str] = {}
    for line in printed.splitlines():
        name, _, outcome = line.partition(" ")
        if outcome:
            outcomes[name] = outcome
    return outcomes


def test_an_install_reaches_its_proxy_and_no_other_destination(
    tmp_path: Path,
) -> None:
    reason = _unavailable()
    if reason is not None:
        pytest.skip(reason)
    clone = workspace_clone(tmp_path)
    (clone / ".git").mkdir()
    host = _host_address()
    with _listening(host) as proxy_port, _listening(host) as other_port:
        configure(f'[sandbox]\ninstall_proxy = "http://{host}:{proxy_port}"\n')
        tested = (
            f"podman {_version(['podman', '--version'])}, "
            f"pasta {_version(['pasta', '--version'])}"
        )
        print(f"tested with {tested}")
        result = podman.install(
            clone,
            PYTHON_DEFAULTS.image,
            ["bash", "-c", _probe_script(host, proxy_port, other_port)],
            PYTHON_DEFAULTS,
            _INSTALL_TIMEOUT_SECONDS,
        )
    assert _outcomes(result.stdout) == {
        _PROXY: "reachable",
        _OTHER: "unreachable",
        _METADATA: "unreachable",
    }, f"{tested}: {result.stdout}{result.stderr}"

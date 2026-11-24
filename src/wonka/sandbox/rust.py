"""The Rust toolchain an image holds, so rustup never reaches for another.

A `rust-toolchain.toml` that names another patch version, or a component,
would have rustup download a toolchain into the read-only image, which fails
offline. `RUSTUP_TOOLCHAIN` set to the image's own toolchain wins over that
file. The official images install exactly one toolchain, the version their
`RUST_VERSION` variable names, so the image's own configuration says which,
without starting a container.
"""

from __future__ import annotations

import json
import logging
import shlex
import subprocess

logger = logging.getLogger(__name__)
# The variable the official Rust images set to the toolchain they install.
_IMAGE_VARIABLE = "RUST_VERSION"
_INSPECT_TIMEOUT_SECONDS = 60
_PULL_TIMEOUT_SECONDS = 600


def _podman(arguments: list[str], timeout: int) -> subprocess.CompletedProcess[str]:
    """Run a podman command that starts no container."""
    logger.debug("$ %s", shlex.join(arguments))
    return subprocess.run(  # noqa: S603
        arguments, text=True, capture_output=True, timeout=timeout, check=False
    )


def _environment(image: str) -> list[object] | None:
    """Return the variables the local image sets, or None when it is not here."""
    result = _podman(
        ["podman", "image", "inspect", "--format", "{{json .Config.Env}}", image],
        _INSPECT_TIMEOUT_SECONDS,
    )
    if result.returncode:
        return None
    try:
        listed = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    return listed if isinstance(listed, list) else []


def image_toolchain(image: str) -> str | None:
    """Return the Rust toolchain the image installs, or None when it names none.

    An image not here yet is pulled first, as `podman run` would. One that
    cannot be pulled, or sets no `RUST_VERSION`, such as a repository's own,
    names none, and rustup then picks the toolchain as it would anywhere.
    """
    try:
        variables = _environment(image)
        if variables is None:
            _podman(["podman", "pull", "--quiet", image], _PULL_TIMEOUT_SECONDS)
            variables = _environment(image) or []
    except (OSError, subprocess.TimeoutExpired) as error:
        logger.debug("rust toolchain of %s: %s", image, error)
        return None
    prefix = f"{_IMAGE_VARIABLE}="
    for variable in variables:
        if isinstance(variable, str) and variable.startswith(prefix):
            return variable.removeprefix(prefix).strip() or None
    return None

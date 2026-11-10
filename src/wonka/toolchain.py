"""The image and commands that install, test, and lint a repository's code.

A repository's files name its toolchain: `uv.lock` means Python, and `go.mod`
without a `uv.lock` means Go. `[repositories."<owner>/<repository>"]` overrides
what the files say, and with `install` and `test` names a toolchain for a
repository with neither file, which runs in the sandbox.
"""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from wonka import settings
from wonka.config import RepositorySettings

PYTHON = "python"
GO = "go"
# A repository with neither file, whose section names its commands.
CUSTOM = "custom"
# The official image carries the Go toolchain and its C compiler for cgo code.
GO_IMAGE = "golang:1.24"
# A Go test runs offline against the modules the install downloaded; it never
# fetches a toolchain of its own.
GO_TEST_VARIABLES = {
    "GOFLAGS": "-mod=mod",
    "GOPROXY": "off",
    "GOTOOLCHAIN": "local",
}


class ToolchainError(ValueError):
    """No toolchain can be resolved for a repository, naming the setting to fix."""


@dataclass(frozen=True)
class Toolchain:
    """What runs a repository's code: an image, an install, a test, and lints.

    Commands are written as a person writes them and split with `shlex` where
    they run. `image` None runs Python code on the host; Go always runs in an
    image. `test_variables` reach the test command only.
    """

    name: str
    image: str | None
    install: str
    test: str
    lint: tuple[str, ...] = ()
    test_variables: Mapping[str, str] = field(default_factory=dict)

    @property
    def runs_pytest(self) -> bool:
        """Whether the test command is pytest, with its exit codes and xdist."""
        return shlex.split(self.test)[:1] == ["pytest"]


PYTHON_DEFAULTS = Toolchain(
    name=PYTHON,
    image=None,
    install="uv sync --frozen",
    test="pytest",
    lint=("ruff check", "ruff format"),
)
GO_DEFAULTS = Toolchain(
    name=GO,
    image=GO_IMAGE,
    install="go mod download",
    test="go test ./...",
    test_variables=GO_TEST_VARIABLES,
)


def detect(repository: Path) -> str | None:
    """Return the toolchain kind a repository's files name, or None for neither."""
    if (repository / "uv.lock").is_file():
        return PYTHON
    if (repository / "go.mod").is_file():
        return GO
    return None


def resolve(repository: Path, slug: str) -> Toolchain:
    """Return the repository's toolchain, with its `[repositories]` overrides.

    Raises `ToolchainError` naming `[repositories."<slug>"]` when neither a file
    nor that section names a toolchain, and `[sandbox] image` when one that runs
    only in the sandbox has no sandbox to run in.
    """
    kind = detect(repository)
    section = settings.repositories().get(slug, RepositorySettings())
    image = settings.sandbox_image()
    if kind is None and not names_commands(section):
        raise ToolchainError(
            f"{slug} has neither uv.lock nor go.mod, so Wonka cannot detect its "
            f"toolchain. Commit one of them, or set install and test in "
            f'[repositories."{slug}"].'
        )
    if kind == PYTHON:
        defaults = replace(PYTHON_DEFAULTS, image=image)
    elif image is None:
        raise ToolchainError(
            f"{slug} runs only in the sandbox, as every toolchain but Python does: "
            "set [sandbox] image in the config file to turn the sandbox on."
        )
    elif kind == GO:
        defaults = GO_DEFAULTS
    else:
        defaults = Toolchain(CUSTOM, image, section.install or "", section.test or "")
    return _apply_overrides(defaults, section)


def names_commands(section: RepositorySettings) -> bool:
    """Whether a repository's section says how to install and test its code."""
    return bool(section.install and section.test)


def _apply_overrides(defaults: Toolchain, section: RepositorySettings) -> Toolchain:
    """Return the defaults with every field the repository's section sets."""
    return replace(
        defaults,
        image=section.image or defaults.image,
        install=section.install or defaults.install,
        test=section.test or defaults.test,
        lint=defaults.lint if section.lint is None else section.lint,
    )

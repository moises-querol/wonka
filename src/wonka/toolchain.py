"""The image and commands that install, test, and lint a repository's code.

A repository's files name its toolchain: `uv.lock` means Python, `go.mod`
without a `uv.lock` means Go, and `package-lock.json` without either means Node.
`[toolchains.<name>]` sets a toolchain's image, which only Python may go
without, and `[repositories."<owner>/<repository>"]` overrides what the files
say, and with `install`, `test`, and `image` names a toolchain for a repository
with none of them.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from wonka import settings
from wonka.config import RepositorySettings
from wonka.git.process import execute

PYTHON = "python"
GO = "go"
NODE = "node"
# A repository with neither file, whose section names its commands.
CUSTOM = "custom"
# The official image carries the Go toolchain and its C compiler for cgo code.
# Built-in images name their registry, since a short name such as `golang` only
# resolves where Podman's short-name aliases are installed.
GO_IMAGE = "docker.io/library/golang:1.24"
# A Go test runs offline against the modules the install downloaded; it never
# fetches a toolchain of its own.
GO_TEST_VARIABLES = {
    "GOFLAGS": "-mod=mod",
    "GOPROXY": "off",
    "GOTOOLCHAIN": "local",
}
# The official image of the active Node LTS, with npm, git, make, and the C
# compiler that native modules build with.
NODE_IMAGE = "docker.io/library/node:26"
# Under CI, test runners such as Jest and Vitest run once instead of watching.
NODE_TEST_VARIABLES = {"CI": "true"}
NODE_LOCK = "package-lock.json"
NODE_PACKAGE = "package.json"
# The lint command a Node repository gets when its package.json defines one.
_NODE_LINT = "npm run lint"
_IGNORE_CHECK_TIMEOUT = 60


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
NODE_DEFAULTS = Toolchain(
    name=NODE,
    image=NODE_IMAGE,
    install="npm ci",
    test="npm test",
    test_variables=NODE_TEST_VARIABLES,
)


def detect(repository: Path) -> str | None:
    """Return the toolchain kind a repository's files name, or None for neither."""
    if (repository / "uv.lock").is_file():
        return PYTHON
    if (repository / "go.mod").is_file():
        return GO
    if (repository / NODE_LOCK).is_file():
        return NODE
    return None


def resolve(repository: Path, slug: str) -> Toolchain:
    """Return the repository's toolchain, with its `[repositories]` overrides.

    Raises `ToolchainError` naming `[repositories."<slug>"]` when neither a file
    nor that section names a toolchain, or when the section names commands but
    no image for them, since only Python runs outside the sandbox.
    """
    kind = detect(repository)
    section = settings.repositories().get(slug, RepositorySettings())
    if kind is None and not names_commands(section):
        has_package = (repository / NODE_PACKAGE).is_file()
        raise ToolchainError(undetected(slug, has_package=has_package))
    if kind == PYTHON:
        defaults = replace(PYTHON_DEFAULTS, image=settings.toolchain_image(PYTHON))
    elif kind == GO:
        defaults = replace(GO_DEFAULTS, image=settings.toolchain_image(GO) or GO_IMAGE)
    elif kind == NODE:
        defaults = _node_defaults(repository, slug, section)
    elif section.image is None:
        raise ToolchainError(
            f'{slug} names its commands in [repositories."{slug}"], which run '
            "only in the sandbox: set image there too."
        )
    else:
        defaults = Toolchain(
            CUSTOM, section.image, section.install or "", section.test or ""
        )
    if kind in (NODE, None) and (repository / NODE_PACKAGE).is_file():
        _check_node_modules_ignored(repository, slug)
    return _apply_overrides(defaults, section)


def undetected(slug: str, *, has_package: bool) -> str:
    """Say why no toolchain was detected, and what names one.

    `has_package` says the repository has a package.json without its lock file.
    """
    section = f'[repositories."{slug}"]'
    if has_package:
        return (
            f"{slug} has a {NODE_PACKAGE} but no {NODE_LOCK}, so Wonka cannot "
            f"tell how to install it. Commit {NODE_LOCK}, or set install and test "
            f"in {section}, such as for pnpm or Yarn."
        )
    return (
        f"{slug} has none of uv.lock, go.mod, or {NODE_LOCK}, so Wonka cannot "
        f"detect its toolchain. Commit one of them, or set install and test in "
        f"{section}."
    )


def package_scripts(text: str) -> dict[str, object]:
    """Return the `scripts` table of a package.json's text, or {} without one.

    Raises ValueError when the text is not JSON.
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"{NODE_PACKAGE} is not valid JSON: {error}") from error
    scripts = data.get("scripts") if isinstance(data, dict) else None
    return scripts if isinstance(scripts, dict) else {}


def _node_defaults(
    repository: Path, slug: str, section: RepositorySettings
) -> Toolchain:
    """Return Node's defaults, with `npm run lint` when package.json has one.

    A repository that runs `npm test` must define its test script.
    """
    package = repository / NODE_PACKAGE
    try:
        scripts = package_scripts(package.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ToolchainError(f"{slug}: {error}") from error
    if section.test is None and not scripts.get("test"):
        raise ToolchainError(
            f"{slug}'s {NODE_PACKAGE} has no test script for npm test to run. "
            f'Add scripts.test to it, or set test in [repositories."{slug}"].'
        )
    lint = (_NODE_LINT,) if scripts.get("lint") else ()
    image = settings.toolchain_image(NODE) or NODE_IMAGE
    return replace(NODE_DEFAULTS, image=image, lint=lint)


def _check_node_modules_ignored(repository: Path, slug: str) -> None:
    """Stop unless git ignores node_modules, which Wonka would otherwise commit.

    The trailing slash asks about a folder, so a `node_modules/` pattern matches
    before any install has made one.
    """
    result = execute(
        ["git", "check-ignore", "--quiet", "node_modules/"],
        timeout=_IGNORE_CHECK_TIMEOUT,
        cwd=repository,
    )
    if result.returncode:
        raise ToolchainError(
            f"{slug} does not ignore node_modules, so Wonka would commit the "
            "installed packages. Add node_modules/ to its .gitignore."
        )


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

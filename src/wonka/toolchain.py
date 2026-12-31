"""The image and commands that install, test, and lint a repository's code.

A folder's files name its toolchain: `uv.lock` means Python, `go.mod` without
a `uv.lock` means Go, `Cargo.lock` without either means Rust, and
`package-lock.json` without any of them means Node. The
repository's root and each top-level folder git does not ignore may name one,
so a Python project can keep a Node app in `web/`. A toolchain's image is the
one `[toolchains.<name>]` names, in the config Wonka ships or the user's, with
`{version}` replaced by the version the folder declares; and
`[repositories."<owner>/<repository>"]` overrides what the root's files say,
names a toolchain for a root with none of them with `install`, `test`, and
`image`, and with `folders` lists the folders to look in instead of the
top-level ones.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
import tomllib
from collections.abc import (
    Callable,
    Collection,
    Container,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePath, PurePosixPath

from wonka import confined, settings
from wonka.config import RepositorySettings, SettingSource
from wonka.git.process import execute

PYTHON = "python"
GO = "go"
NODE = "node"
RUST = "rust"
# A repository with neither file, whose section names its commands.
CUSTOM = "custom"
# The folder of a toolchain at the repository's root.
ROOT = "."
# Where an image takes the version the folder declares.
VERSION = "{version}"
logger = logging.getLogger(__name__)
# Go makes the folders of its module cache read-only unless this flag keeps
# them writable, and a read-only folder is one deletion cannot empty.
GO_WRITABLE_MODULE_CACHE = "-modcacherw"
# A Go test runs offline against the modules the install downloaded; it never
# fetches a toolchain of its own.
GO_TEST_VARIABLES = {
    "GOFLAGS": f"-mod=mod {GO_WRITABLE_MODULE_CACHE}",
    "GOPROXY": "off",
    "GOTOOLCHAIN": "local",
}
# Under CI, test runners such as Jest and Vitest run once instead of watching.
NODE_TEST_VARIABLES = {"CI": "true"}
NODE_LOCK = "package-lock.json"
RUST_LOCK = "Cargo.lock"
RUST_MANIFEST = "Cargo.toml"
# The folder cargo builds into, beside a crate's Cargo.toml and Cargo.lock.
RUST_TARGET = "target"
# The files that name a Rust folder's version, the first one found deciding.
RUST_VERSION_FILES = ("rust-toolchain.toml", "rust-toolchain")
# A stable channel of one minor version, such as `1.85` or `1.85.0`.
_RUST_CHANNEL = re.compile(r"(1\.\d+)(?:\.\d+)?")
NODE_PACKAGE = "package.json"
# The files that name a Node folder's version, before package.json's engines.
NODE_VERSION_FILES = (".nvmrc", ".node-version")
# go.mod's `toolchain go1.X…` line, and its `go 1.X…` directive.
_GO_TOOLCHAIN = re.compile(r"^toolchain\s+go(1\.\d+)", re.MULTILINE)
_GO_DIRECTIVE = re.compile(r"^go\s+(1\.\d+)", re.MULTILINE)
# One Node major version, such as `22`, `v22.3.0`, `22.x`, or `^22`.
_NODE_MAJOR = re.compile(r"[\^~]?v?(\d+)(?:\.(?:\d+|x|\*))*")
# The file that names each toolchain, in the order that decides between them.
LOCK_FILES = (
    ("uv.lock", PYTHON),
    ("go.mod", GO),
    (RUST_LOCK, RUST),
    (NODE_LOCK, NODE),
)
# The lock files as a message lists them.
_LOCK_NAMES = "uv.lock, go.mod, Cargo.lock, or package-lock.json"
# The languages GitHub names that each toolchain runs.
LANGUAGES = {
    "Python": PYTHON,
    "Go": GO,
    "Rust": RUST,
    "JavaScript": NODE,
    "TypeScript": NODE,
}
# The share of a repository's code a language needs for its missing toolchain
# to be worth a warning.
UNCOVERED_SHARE = 0.1
# The lint command a Node folder gets when its package.json defines one.
_NODE_LINT = "npm run lint"
NODE_TSCONFIG = "tsconfig.json"
# The script a Node folder's package.json may define to type-check it.
NODE_TYPECHECK_SCRIPT = "typecheck"
NODE_TYPECHECK = f"npm run {NODE_TYPECHECK_SCRIPT}"
# The local compiler only: --no-install never downloads one.
_TSC = "npx --no-install tsc"
NODE_TSC = f"{_TSC} --noEmit"
# Build mode follows project references, which plain tsc skips; it needs
# TypeScript 5.6 for --noEmit, and writes a .tsbuildinfo per project.
NODE_TSC_BUILD = f"{_TSC} -b --noEmit"
# tsconfig.json is JSONC, so a key is found in its text rather than parsed.
_REFERENCES = re.compile(r'"references"\s*:')
_IGNORE_CHECK_TIMEOUT = 60


class ToolchainError(ValueError):
    """No toolchain can be resolved for a repository, naming the setting to fix."""


# A file of one folder by its name: its text, or None when it has none.
Reader = Callable[[str], str | None]


@dataclass(frozen=True)
class Toolchain:
    """What runs one folder's code: an image, an install, a test, lints, a type check.

    Commands are written as a person writes them and split with `shlex` where
    they run, inside `folder`, relative to the repository's root, in a
    container of `image`. `test` None means the folder has no tests to run,
    such as a Node app without a test script. `typecheck` None means the
    folder is not type-checked. `test_variables` reach the test and type check
    commands only. `image_source` says where its image came from: `default`,
    `config`, or `repository`. `slug` is the `<owner>/<repository>` whose code
    it runs, which `resolve` sets.
    """

    name: str
    image: str
    install: str
    test: str | None
    lint: tuple[str, ...] = ()
    typecheck: str | None = None
    test_variables: Mapping[str, str] = field(default_factory=dict)
    folder: str = ROOT
    image_source: SettingSource = field(default="default", compare=False)
    slug: str = field(default="", compare=False)

    @property
    def runs_pytest(self) -> bool:
        """Whether the test command is pytest, with its exit codes and xdist."""
        return self.test is not None and shlex.split(self.test)[:1] == ["pytest"]

    @property
    def checks(self) -> tuple[str, ...]:
        """The commands Wonka runs after each round, whose failure fails it."""
        return tuple(
            command for command in (self.test, self.typecheck) if command is not None
        )

    @property
    def place(self) -> str:
        """Say where its commands run, such as ` in web/`, or nothing at the root."""
        return "" if self.folder == ROOT else f" in {self.folder}/"

    def directory(self, repository: Path) -> Path:
        """Return the folder of a clone its commands run in."""
        return repository / self.folder


# Each toolchain's commands; its image comes from `[toolchains.<name>]`.
PYTHON_DEFAULTS = Toolchain(
    name=PYTHON,
    image="",
    install="uv sync --frozen",
    test="pytest",
    lint=("ruff check", "ruff format"),
)
GO_DEFAULTS = Toolchain(
    name=GO,
    image="",
    install="go mod download",
    test="go test ./...",
    test_variables=GO_TEST_VARIABLES,
)
NODE_DEFAULTS = Toolchain(
    name=NODE,
    image="",
    install="npm ci",
    test="npm test",
    test_variables=NODE_TEST_VARIABLES,
)
# No lint by default: the official Rust image has neither clippy nor rustfmt.
RUST_DEFAULTS = Toolchain(
    name=RUST,
    image="",
    install="cargo fetch --locked",
    test="cargo test --workspace --locked",
)
_DEFAULTS = {
    PYTHON: PYTHON_DEFAULTS,
    GO: GO_DEFAULTS,
    RUST: RUST_DEFAULTS,
    NODE: NODE_DEFAULTS,
}


def default_install(name: str) -> str | None:
    """Return the install command of toolchain `name`, or None for a custom one."""
    defaults = _DEFAULTS.get(name)
    return defaults.install if defaults else None


def kind(names: Container[str]) -> str | None:
    """Return the toolchain kind a folder's file names name, or None for none."""
    return next((name for lock, name in LOCK_FILES if lock in names), None)


def detect(folder: Path) -> str | None:
    """Return the toolchain kind a folder's files name, or None for none."""
    return kind({lock for lock, _ in LOCK_FILES if (folder / lock).is_file()})


def subfolders(
    paths: Iterable[str], folders: Sequence[str] | None = None
) -> dict[str, str]:
    """Return each folder's toolchain kind, from a list of file paths.

    The paths are relative to the root, as a repository's tree lists them. The
    folders are `folders`, or without them every top-level one that does not
    start with a dot; a folder without a lock file is left out.
    """
    names: dict[str, set[str]] = {}
    for path in paths:
        file = PurePosixPath(path)
        folder = str(file.parent)
        if folders is None:
            listed = len(file.parts) == 2 and not folder.startswith(".")
        else:
            listed = folder in folders
        if listed:
            names.setdefault(folder, set()).add(file.name)
    found = {folder: kind(files) for folder, files in sorted(names.items())}
    return {folder: name for folder, name in found.items() if name is not None}


def resolve(repository: Path, slug: str) -> tuple[Toolchain, ...]:
    """Return the repository's toolchains, the root's first, with its overrides.

    The `[repositories]` section's commands and image apply to the root's
    toolchain. Raises `ToolchainError` naming `[repositories."<slug>"]` when no
    folder names a toolchain, when the section overrides a root that has none,
    when the section names commands but no image for them to run in, or when
    no toolchain has tests to run.
    """
    section = settings.repositories().get(slug, RepositorySettings())
    root = _root(repository, slug, section)
    others = tuple(
        _toolchain(repository, slug, folder, name)
        for folder, name in _folder_kinds(repository, section).items()
    )
    toolchains = (root, *others) if root else others
    if not toolchains:
        has_package = (repository / NODE_PACKAGE).is_file()
        raise ToolchainError(undetected(slug, has_package=has_package))
    if all(toolchain.test is None for toolchain in toolchains):
        raise ToolchainError(_no_tests(slug, toolchains[0]))
    return tuple(replace(toolchain, slug=slug) for toolchain in toolchains)


def _root(repository: Path, slug: str, section: RepositorySettings) -> Toolchain | None:
    """Return the root's toolchain with the section's overrides, or None."""
    name = detect(repository)
    if name is not None:
        toolchain = _toolchain(repository, slug, ROOT, name, section)
        return _apply_overrides(toolchain, section)
    if names_commands(section):
        if section.image is None:
            raise ToolchainError(
                f'{slug} names its commands in [repositories."{slug}"], which run '
                "only in the sandbox: set image there too."
            )
        if (repository / NODE_PACKAGE).is_file():
            _check_node_modules_ignored(repository, slug, ROOT)
        return Toolchain(
            CUSTOM,
            custom_image(slug, section.image),
            section.install or "",
            section.test,
            lint=section.lint or (),
            image_source="config",
        )
    if (repository / RUST_MANIFEST).is_file():
        raise ToolchainError(undetected(slug, has_package=False, has_crate=True))
    if section.image or section.install or section.test or section.lint:
        raise ToolchainError(
            f'[repositories."{slug}"] overrides the toolchain at the root of '
            f"{slug}, which has none of {_LOCK_NAMES}. Set "
            "install, test, and image there to name one, or remove them."
        )
    return None


def _toolchain(
    repository: Path,
    slug: str,
    folder: str,
    name: str,
    section: RepositorySettings | None = None,
) -> Toolchain:
    """Return the defaults of the toolchain `name` for one folder, in its image.

    `section` is the root's `[repositories]` section: its image wins over the
    toolchain's, and its test command spares a Node root a test script.
    """
    directory = repository / folder
    if name == NODE:
        test = section.test if section else None
        defaults = _node_defaults(repository, slug, folder, test)
    else:
        defaults = _DEFAULTS[name]
    override = section.image if section else None
    image, source = sourced_image(
        name, folder_reader(repository, folder), slug, override
    )
    if (directory / NODE_PACKAGE).is_file():
        _check_node_modules_ignored(repository, slug, folder)
    if name == RUST:
        _check_target_ignored(repository, slug, folder)
    return replace(defaults, image=image, folder=folder, image_source=source)


def folder_reader(repository: Path, folder: str = ROOT) -> Reader:
    """Return a reader of one folder's files in a clone, through no link."""

    def read(name: str) -> str | None:
        return confined.read_text(repository, PurePath(folder, name))

    return read


def go_version(read: Reader) -> str | None:
    """Return `1.X` from go.mod's `toolchain go1.X…` line, else its `go 1.X…`."""
    text = read("go.mod")
    if text is None:
        return None
    found = _GO_TOOLCHAIN.search(text) or _GO_DIRECTIVE.search(text)
    return found[1] if found else None


def node_version(read: Reader) -> str | None:
    """Return the Node major version a folder names, or None for none.

    The first of `.nvmrc`, `.node-version`, and `engines.node` in package.json
    that the folder has decides; a value other than one major version, such as
    `lts/*` or `>=18`, names none.
    """
    for name in NODE_VERSION_FILES:
        text = read(name)
        if text is not None:
            return _node_major(next(iter(text.split()), ""))
    package = read(NODE_PACKAGE)
    if package is None:
        return None
    try:
        data = json.loads(package)
    except json.JSONDecodeError:
        return None
    engines = data.get("engines") if isinstance(data, dict) else None
    wanted = engines.get("node") if isinstance(engines, dict) else None
    return _node_major(wanted) if isinstance(wanted, str) else None


def _node_major(value: str) -> str | None:
    """Return the major version a value names, if it names exactly one."""
    found = _NODE_MAJOR.fullmatch(value.strip())
    return found[1] if found else None


def rust_version(read: Reader) -> str | None:
    """Return `1.X` from the `channel` of a folder's rust-toolchain file, or None.

    `rust-toolchain.toml` comes before `rust-toolchain`, which may also hold
    the channel alone. A channel other than a stable `1.X` or `1.X.Y`, such as
    `stable` or `nightly-2025-01-01`, names none.
    """
    for name in RUST_VERSION_FILES:
        text = read(name)
        if text is not None:
            return _rust_channel(text)
    return None


def _rust_channel(text: str) -> str | None:
    """Return the minor version a rust-toolchain file's channel names, if any."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        channel: object = next(iter(text.split()), "")
    else:
        table = data.get("toolchain")
        channel = table.get("channel") if isinstance(table, dict) else None
    if not isinstance(channel, str):
        return None
    found = _RUST_CHANNEL.fullmatch(channel.strip())
    return found[1] if found else None


# How each toolchain reads the version a folder declares; one without a reader
# always runs its `default_version`.
VERSION_READERS: Mapping[str, Callable[[Reader], str | None]] = {
    GO: go_version,
    RUST: rust_version,
    NODE: node_version,
}


def declared_version(name: str, read: Reader) -> str | None:
    """Return the version of toolchain `name` a folder declares, or None."""
    reader = VERSION_READERS.get(name)
    return reader(read) if reader else None


def toolchain_image(
    name: str, read: Reader, slug: str, override: str | None = None
) -> str:
    """Return the image a folder of toolchain `name` runs in, as `sourced_image`."""
    return sourced_image(name, read, slug, override)[0]


def sourced_image(
    name: str, read: Reader, slug: str, override: str | None = None
) -> tuple[str, SettingSource]:
    """Return the image a folder of toolchain `name` runs in, and its source.

    The repository's `.wonka.yaml` image wins over `override`, the root's
    `[repositories]` image, which wins over the user's `[toolchains.<name>]`
    keys, which win over the shipped ones. `{version}` in any becomes the
    folder's declared version, or else the toolchain's `default_version`. The
    repository's image is used only when one of the operator's
    `allowed_images` matches it once its version is filled in; otherwise the
    operator's image runs.
    """
    configured = settings.toolchain_image(name)
    version = declared_version(name, read) or configured.default_version
    table = f"[toolchains.{name}]"
    wanted = settings.repository_image(name)
    if wanted is not None:
        image = _repository_image(name, wanted, version)
        if image is not None:
            return image, "repository"
    if override is not None:
        where = f'[repositories."{slug}"]'
        return fill_version(override, version, where, table), "config"
    source: SettingSource = "config" if configured.configured else "default"
    return fill_version(configured.image, version, table, table), source


def _repository_image(name: str, wanted: str, version: str | None) -> str | None:
    """Return the repository file's image with its version, or None when refused."""
    if VERSION in wanted and version is None:
        logger.warning(
            "Ignored toolchains.%s.image %r and kept the operator's image, because "
            "it has %s but the folder declares no version",
            name,
            wanted,
            VERSION,
        )
        return None
    image = wanted.replace(VERSION, version or "")
    patterns = settings.allowed_images()
    if not settings.is_allowed_image(image, patterns):
        logger.warning(
            "Ignored toolchains.%s.image %r and kept the operator's image, because "
            "it matches none of allowed_images (%s)",
            name,
            image,
            ", ".join(patterns) or "none",
        )
        return None
    return image


def custom_image(slug: str, image: str) -> str:
    """Return the image of a root no toolchain's files name, which has no version."""
    where = f'[repositories."{slug}"]'
    if VERSION in image:
        raise ToolchainError(
            f"{where} image {image!r} has {VERSION}, but {slug}'s root names no "
            "toolchain whose version could go there. Name the image's tag."
        )
    return image


def fill_version(image: str, version: str | None, where: str, table: str) -> str:
    """Put the version in an image's `{version}`, or raise naming the table."""
    if VERSION not in image:
        return image
    if version is None:
        raise ToolchainError(
            f"{where} image {image!r} has {VERSION}, but the folder declares no "
            f"version and {table} sets no default_version. Set one there."
        )
    return image.replace(VERSION, version)


def _folder_kinds(repository: Path, section: RepositorySettings) -> dict[str, str]:
    """Return each folder that names a toolchain, other than the root, by kind.

    The section's `folders` are the ones looked in; without them, every
    top-level folder that git does not ignore is.
    """
    if section.folders is not None:
        found = {folder: detect(repository / folder) for folder in section.folders}
        return {folder: name for folder, name in found.items() if name is not None}
    paths = [
        f"{folder.name}/{lock}"
        for folder in repository.iterdir()
        if folder.is_dir()
        for lock, _ in LOCK_FILES
        if (folder / lock).is_file()
    ]
    candidates = subfolders(paths)
    ignored = _ignored(repository, list(candidates))
    return {
        folder: name for folder, name in candidates.items() if folder not in ignored
    }


def _ignored(repository: Path, folders: Sequence[str]) -> set[str]:
    """Return the folders among `folders` that git ignores in the clone."""
    if not folders:
        return set()
    result = execute(
        ["git", "check-ignore", "--", *(f"{folder}/" for folder in folders)],
        timeout=_IGNORE_CHECK_TIMEOUT,
        cwd=repository,
    )
    return {line.strip().rstrip("/") for line in result.stdout.splitlines()}


def undetected(slug: str, *, has_package: bool, has_crate: bool = False) -> str:
    """Say why no toolchain was detected, and what names one.

    `has_package` says the repository has a package.json without its lock
    file, and `has_crate` a Cargo.toml without its own.
    """
    section = f'[repositories."{slug}"]'
    if has_crate:
        return (
            f"{slug} has a {RUST_MANIFEST} but no {RUST_LOCK}, so Wonka cannot "
            f"install its crates as locked. Commit {RUST_LOCK}, or set install, "
            f"test, and image in {section}."
        )
    if has_package:
        return (
            f"{slug} has a {NODE_PACKAGE} but no {NODE_LOCK}, so Wonka cannot "
            f"tell how to install it. Commit {NODE_LOCK}, or set install and test "
            f"in {section}, such as for pnpm or Yarn."
        )
    return (
        f"{slug} has none of {_LOCK_NAMES} at its root or in a "
        f"top-level folder, so Wonka cannot detect its toolchain. Commit one of "
        f"them, or set install and test in {section}."
    )


def _no_tests(slug: str, toolchain: Toolchain) -> str:
    """Say that no toolchain has tests, so Wonka could check none of the work."""
    package = f"{toolchain.folder}/{NODE_PACKAGE}".removeprefix("./")
    return (
        f"{slug}'s {package} has no test script for npm test to run. "
        f'Add scripts.test to it, or set test in [repositories."{slug}"].'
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
    repository: Path, slug: str, folder: str, test: str | None
) -> Toolchain:
    """Return Node's defaults for one folder, with the scripts its package.json has.

    `npm test` runs only where package.json defines a test script, unless the
    section names the test command; `npm run lint` only where it defines a lint
    script. A folder with a tsconfig.json is type-checked: by its typecheck
    script, otherwise by the local compiler without emitting files, in build
    mode where the tsconfig.json has project references.
    """
    where = "" if folder == ROOT else f" in {folder}/"
    text = confined.read_text(repository, PurePath(folder, NODE_PACKAGE))
    if text is None:
        raise ToolchainError(
            f"{slug}{where}: {NODE_PACKAGE} is a link or not a regular file."
        )
    try:
        scripts = package_scripts(text)
    except ValueError as error:
        raise ToolchainError(f"{slug}{where}: {error}") from error
    lint = (_NODE_LINT,) if scripts.get("lint") else ()
    has_test = test is not None or bool(scripts.get("test"))
    return replace(
        NODE_DEFAULTS,
        lint=lint,
        test=NODE_DEFAULTS.test if has_test else None,
        typecheck=_node_typecheck(repository, folder, scripts),
    )


def _node_typecheck(
    repository: Path, folder: str, scripts: Mapping[str, object]
) -> str | None:
    """Return the command that type-checks a Node folder, or None without a tsconfig."""
    tsconfig = confined.read_text(repository, PurePath(folder, NODE_TSCONFIG))
    if tsconfig is None:
        return None
    if scripts.get(NODE_TYPECHECK_SCRIPT):
        return NODE_TYPECHECK
    return NODE_TSC_BUILD if _REFERENCES.search(tsconfig) else NODE_TSC


def _check_node_modules_ignored(repository: Path, slug: str, folder: str) -> None:
    """Stop unless git ignores node_modules, which Wonka would otherwise commit."""
    _check_ignored(repository, slug, folder, "node_modules", "the installed packages")


def _check_target_ignored(repository: Path, slug: str, folder: str) -> None:
    """Stop unless git ignores a Rust folder's target, which cargo never ignores."""
    _check_ignored(repository, slug, folder, RUST_TARGET, "what cargo builds")


def _check_ignored(
    repository: Path, slug: str, folder: str, name: str, holding: str
) -> None:
    """Stop unless git ignores a folder's `name`, which Wonka would otherwise commit.

    The trailing slash asks about a folder, so a `name/` pattern matches
    before any install or build has made one.
    """
    ignored = PurePosixPath(folder, name)
    result = execute(
        ["git", "check-ignore", "--quiet", f"{ignored}/"],
        timeout=_IGNORE_CHECK_TIMEOUT,
        cwd=repository,
    )
    if result.returncode:
        raise ToolchainError(
            f"{slug} does not ignore {ignored}, so Wonka would commit "
            f"{holding}. Add {name}/ to its .gitignore."
        )


def names_commands(section: RepositorySettings) -> bool:
    """Whether a repository's section says how to install and test its code."""
    return bool(section.install and section.test)


def _apply_overrides(defaults: Toolchain, section: RepositorySettings) -> Toolchain:
    """Return the defaults with every command the repository's section sets.

    Its image is already the defaults', since `_toolchain` fills its version.
    """
    return replace(
        defaults,
        install=section.install or defaults.install,
        test=section.test or defaults.test,
        lint=defaults.lint if section.lint is None else section.lint,
    )


def in_folder(toolchains: Sequence[Toolchain], folder: str) -> Toolchain:
    """Return the toolchain of a folder, written relative to the root.

    Raises ValueError naming the folders that have one.
    """
    wanted = str(PurePosixPath(folder))
    for toolchain in toolchains:
        if toolchain.folder == wanted:
            return toolchain
    folders = ", ".join(f"`{toolchain.folder}`" for toolchain in toolchains)
    raise ValueError(
        f"No toolchain runs in `{folder}`; these folders have one: {folders}."
    )


def uncovered(languages: Mapping[str, int], kinds: Collection[str]) -> list[str]:
    """Return the languages GitHub counts in a repository that no toolchain runs.

    Only a language a toolchain could run, making up at least a tenth of the
    code, is named. A custom toolchain may run any language, so then none is.
    """
    total = sum(languages.values())
    if CUSTOM in kinds or not total:
        return []
    return [
        language
        for language, size in languages.items()
        if LANGUAGES.get(language, CUSTOM) not in (CUSTOM, *kinds)
        and size / total >= UNCOVERED_SHARE
    ]


def uncovered_warning(slug: str, languages: Sequence[str]) -> str:
    """Say which languages no toolchain runs, and how to give them one."""
    return (
        f"{slug} is {UNCOVERED_SHARE:.0%} or more {', '.join(languages)}, but no "
        f"folder names a toolchain that runs it, so Wonka can neither install "
        f"nor test that code. Commit its {_LOCK_NAMES} at the "
        f"root or in a top-level folder, or list a deeper folder in "
        f'[repositories."{slug}"] folders.'
    )

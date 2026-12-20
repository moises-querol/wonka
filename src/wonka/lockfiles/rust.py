"""What `cargo fetch --locked` fetches: `Cargo.lock`, and cargo's configuration.

`--locked` stops when a `Cargo.toml` asks for anything its lock file does not
hold, so the manifests need no check of their own.
"""

from __future__ import annotations

from wonka.lockfiles.model import (
    Inputs,
    Package,
    Reader,
    Table,
    inside,
    join,
    parse_toml,
    places,
    reading,
    string,
    table,
    tables,
)
from wonka.toolchain import RUST, RUST_LOCK, RUST_MANIFEST

LOCKS = (RUST_LOCK,)
_CONFIGS = (".cargo/config.toml", ".cargo/config")
# The tables of cargo's configuration that a fetch does not read.
_HARMLESS = frozenset(
    {
        "alias",
        "cargo-new",
        "doc",
        "env",
        "future-incompat-report",
        "install",
        "profile",
        "target",
        "term",
    }
)
# The programs cargo runs even to fetch.
_BUILD_PROGRAMS = ("rustc", "rustc-wrapper", "rustc-workspace-wrapper")


def read(read_file: Reader, folder: str) -> Inputs:
    """Return what a Rust folder's install fetches."""
    inputs = Inputs()
    above = places(folder)
    for place in above:
        for name in _CONFIGS:
            config = join(place, name)
            with reading(config):
                inputs.set(config, _settings(parse_toml(read_file(config) or "")))
    manifest = join(above[0], RUST_MANIFEST)
    with reading(manifest):
        root = string(
            table(parse_toml(read_file(manifest) or ""), "package"), "workspace"
        )
        elsewhere = inside(above[0], root) if root else None
        if root and elsewhere is None:
            raise ValueError("its workspace is outside the repository")
    if elsewhere is not None and elsewhere not in above:
        above.append(elsewhere)
    for place in above:
        lock = join(place, RUST_LOCK)
        text = read_file(lock)
        if text is not None:
            with reading(lock):
                inputs.add(lock, *parse_lock(text))
    return inputs


def _settings(config: Table) -> Table:
    settings = {key: value for key, value in config.items() if key not in _HARMLESS}
    build = table(settings, "build")
    settings["build"] = {key: build[key] for key in _BUILD_PROGRAMS if key in build}
    return {key: value for key, value in settings.items() if value != {}}


def parse_lock(text: str) -> set[Package]:
    """Return the packages of a `Cargo.lock` that come from outside the repository.

    A crate of the repository has no source there. Patches that nothing uses
    count, since cargo fetches them too.
    """
    data = parse_toml(text)
    checksums = table(data, "metadata")
    entries = [*tables(data, "package"), *tables(table(data, "patch"), "unused")]
    packages = set()
    for entry in entries:
        name = string(entry, "name", required=True)
        version = string(entry, "version", required=True)
        source = string(entry, "source")
        if not source:
            if "checksum" in entry:
                raise ValueError(f"{name} has a checksum but no source")
            continue
        # Lock files of version 1 keep the checksums apart.
        digest = string(entry, "checksum") or string(
            checksums, f"checksum {name} {version} ({source})"
        )
        replaced = string(entry, "replace")
        where = f"{source} replaced by {replaced}" if replaced else source
        hashes = frozenset({digest} if digest else ())
        packages.add(Package(RUST, name, version, where, hashes))
    return packages

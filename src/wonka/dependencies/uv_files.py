"""Edits to a project's files that keep uv from building, undone once it is done.

uv builds a package, or a project of the repository, only to learn what it can
also be told: a project's version, or what a package without a wheel needs.
Each edit checks that it changed nothing else, and that undoing it leaves
nothing behind.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence, Set
from dataclasses import dataclass

from wonka.lockfiles.model import Table, parse_toml, shown, string, table, tables
from wonka.lockfiles.python import normal

# No project has this version: a leftover of it is an error.
PLACEHOLDER = "0+wonka.placeholder"
_VERSION_LINE = f'version = "{PLACEHOLDER}"\n'
METADATA_KEY = "dependency-metadata"
_DYNAMIC = re.compile(r"^[ \t]*dynamic[ \t]*=[ \t]*\[", re.MULTILINE)
_LOCKED_METADATA = re.compile(
    r"\[\[manifest\.dependency-metadata\]\]\n.*?\n\n(?=\[)", re.DOTALL
)
_EMPTY_MANIFEST = re.compile(r"^\[manifest\]\n\n(?=\[\[package\]\])", re.MULTILINE)


@dataclass(frozen=True)
class Metadata:
    """What one version of a package needs, as its own metadata would say."""

    name: str
    version: str
    requires: tuple[str, ...] = ()
    extras: tuple[str, ...] = ()
    python: str = ""


@dataclass(frozen=True)
class Edit:
    """A part of a file, and what stands there while uv runs."""

    path: str
    old: str
    new: str

    def undo(self, text: str) -> str:
        if text.count(self.new) != 1:
            raise ValueError(
                f"uv changed a part of {shown(self.path)} that Wonka must put back, "
                "so no package was added."
            )
        return text.replace(self.new, self.old)


def fix_version(path: str, text: str) -> Edit | None:
    """Give a project whose version is computed a fixed one, if it can be.

    None for a project that lists its version, or writes `dynamic` in a way
    that cannot be replaced alone. uv then says what it would have to build.
    """
    data = parse_toml(text)
    project = table(data, "project")
    dynamic = project.get("dynamic")
    if not isinstance(dynamic, list) or "version" not in dynamic:
        return None
    others = [name for name in dynamic if name != "version"]
    new = f'version = "{PLACEHOLDER}"'
    expected = {name: value for name, value in project.items() if name != "dynamic"}
    expected["version"] = PLACEHOLDER
    if others:
        new += f"\ndynamic = {json.dumps(others)}"
        expected["dynamic"] = others
    wanted = data | {"project": expected}
    for start in _DYNAMIC.finditer(text):
        # A comment in the list may hold a bracket too.
        for end in re.finditer(r"\]", text[start.end() :]):
            stop = start.end() + end.end()
            if _parses_to(text[: start.start()] + new + text[stop:], wanted):
                return Edit(path, text[start.start() : stop], new)
    return None


def _parses_to(text: str, wanted: Table) -> bool:
    try:
        return parse_toml(text) == wanted
    except ValueError:
        return False


def lock_versions(lock: str, projects: Iterable[str]) -> str:
    """Give the projects at these paths, as the lock file writes them, the version."""
    for path in projects:
        entry = re.compile(
            r'(\[\[package\]\]\nname = "[^"\n]+"\n)'
            rf"(source = \{{ \w+ = {re.escape(json.dumps(path))} \}}\n)"
        )
        lock = entry.sub(lambda found: f"{found[1]}{_VERSION_LINE}{found[2]}", lock)
    return lock


def unlock_versions(lock: str) -> str:
    return lock.replace(_VERSION_LINE, "")


def check_restored(path: str, text: str) -> None:
    if PLACEHOLDER in text:
        raise ValueError(
            f"{shown(path)} still holds the version Wonka gave a project only while "
            "uv ran, so no package was added."
        )


def tell_metadata(
    path: str, text: str, key: str, known: Sequence[Metadata], names: Set[str]
) -> Edit:
    """Append what uv would build `names` to learn, as the setting `key`.

    Each name gets an entry for any version too, which needs nothing, so uv
    builds none of them whatever version it picks.
    """
    entries = [
        *known,
        *(Metadata(name, "") for name in sorted(names)),
    ]
    added = "".join(f"\n[[{key}]]\n{_entry(entry)}" for entry in entries)
    edit = Edit(path, "", added)
    try:
        parse_toml(text + added)
    except ValueError as error:
        raise ValueError(
            f"{shown(path)} sets dependency-metadata in a form that Wonka cannot "
            "extend, and uv needs it to build nothing. Add the packages on the base "
            "branch yourself."
        ) from error
    return edit


def _entry(entry: Metadata) -> str:
    values = {
        "name": entry.name,
        "version": entry.version,
        "requires-dist": list(entry.requires),
        "requires-python": entry.python,
        "provides-extra": list(entry.extras),
    }
    lines = [
        f"{name} = {json.dumps(value, ensure_ascii=False)}\n"
        for name, value in values.items()
        if value or name == "requires-dist"
    ]
    return "".join(lines)


def forget_metadata(lock: str, names: Set[str]) -> str:
    """Remove what uv noted in the lock file of the metadata it was told."""

    def keep(found: re.Match[str]) -> str:
        (entry,) = tables(table(parse_toml(found[0]), "manifest"), METADATA_KEY)
        return "" if string(entry, "name") in names else found[0]

    return _EMPTY_MANIFEST.sub("", _LOCKED_METADATA.sub(keep, lock))


def locked_metadata(lock: Table) -> list[Metadata]:
    """Return what the registry's packages locked without a wheel need.

    The lock file holds no ranges, only what they led to, so each package
    needs exactly the version that is locked now.
    """
    entries = tables(lock, "package")
    versions: dict[str, list[str]] = {}
    for entry in entries:
        if "registry" in table(entry, "source"):
            versions.setdefault(string(entry, "name"), []).append(
                string(entry, "version")
            )
    return [
        Metadata(
            string(entry, "name"),
            string(entry, "version"),
            tuple(_requirements(entry, versions)),
            tuple(table(entry, "optional-dependencies")),
        )
        for entry in entries
        if "registry" in table(entry, "source") and not tables(entry, "wheels")
    ]


def _requirements(entry: Table, versions: Mapping[str, list[str]]) -> Iterable[str]:
    for needed in tables(entry, "dependencies"):
        yield _requirement(needed, versions)
    optional = table(entry, "optional-dependencies")
    for extra in optional:
        for needed in tables(optional, extra):
            yield _requirement(needed, versions, extra)


def _requirement(
    needed: Table, versions: Mapping[str, list[str]], extra: str = ""
) -> str:
    name = string(needed, "name")
    locked = versions.get(name, [])
    version = string(needed, "version") or (locked[0] if len(locked) == 1 else "")
    extras = needed.get("extra")
    text = f"{name}[{','.join(extras)}]" if isinstance(extras, list) else name
    if version:
        text += f"=={version}"
    markers = [f"({marker})"] if (marker := string(needed, "marker")) else []
    if extra:
        markers.append(f"extra == '{extra}'")
    return f"{text} ; {' and '.join(markers)}" if markers else text


def untold_names(
    lock: Table, manifests: Iterable[Table], own: Iterable[Table]
) -> set[str]:
    """Return the packages uv is told nothing of, and so may not build either.

    Those are the ones from somewhere else than a registry, which uv looks up
    in another way, and the ones the project's `own` entries already describe.
    """
    names = {
        string(entry, "name")
        for entry in tables(lock, "package")
        if "registry" not in table(entry, "source")
    }
    for manifest in manifests:
        names |= set(table(table(table(manifest, "tool"), "uv"), "sources"))
    names |= {string(entry, "name") for entry in own}
    return {normal(name) for name in names}

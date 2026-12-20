"""What `go mod download` fetches: the modules `go.mod` requires.

From Go 1.17 on, `go.mod` lists every module the build needs, and the command
fetches those. Below it, or in a workspace, it fetches the whole module graph,
where leaving a requirement out can select a version no file names. So there
any change to the requirements counts.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from wonka.lockfiles.model import (
    Inputs,
    Package,
    Reader,
    inside,
    join,
    places,
    reading,
)
from wonka.toolchain import GO

LOCKS = ("go.mod",)
_SUM = "go.sum"
_WORK = "go.work"
_WORK_SUM = "go.work.sum"
# The first version whose go.mod lists every module.
_LISTS_ALL = (1, 17)
_GO_VERSION = re.compile(r"(\d+)\.(\d+).*", re.ASCII)
# Go's own tokens: a comment, a quoted string, punctuation, or a word, which a
# comment ends.
_TOKEN = re.compile(
    r"""[ \t\r]+|(//.*)|("[^"\\]*"|`[^`]*`)|([()\[\]{},])"""
    r"""|((?:(?!//|["`]|/\*)[^\s()\[\]{},])(?:(?!//|/\*)[^\s()\[\]{},])*)"""
)
# A go.sum line: a module, a version, and a hash.
_SUM_FIELDS = 3
Line = tuple[str, ...]
# A module path and version; a replacement's is empty for every version, or
# for a local folder.
Module = tuple[str, str]


@dataclass
class ModFile:
    """The lines of a go.mod or go.work that decide what is fetched."""

    go: str = ""
    toolchain: str = ""
    require: set[Module] = field(default_factory=set)
    exclude: set[Module] = field(default_factory=set)
    replace: dict[Module, Module] = field(default_factory=dict)
    use: set[str] = field(default_factory=set)

    @property
    def lists_all(self) -> bool:
        found = _GO_VERSION.fullmatch(self.go)
        if self.go and not found:
            raise ValueError("its go line does not name a version")
        return bool(found) and (int(found[1]), int(found[2])) >= _LISTS_ALL


def read(read_file: Reader, folder: str) -> Inputs:
    """Return what a Go folder's install fetches."""
    inputs = Inputs()
    above = places(folder)
    waiting = list(above)
    works: dict[str, ModFile] = {}
    sums: dict[Module, set[str]] = {}
    for place in above:
        file = join(place, _WORK)
        text = read_file(file)
        if text is None:
            continue
        with reading(file):
            works[file] = parse_mod(text)
        waiting += _folders(place, works[file])
        _add_sums(read_file, join(place, _WORK_SUM), sums)
    modules: dict[str, ModFile] = {}
    seen: set[str] = set()
    while waiting:
        place = waiting.pop()
        if place in seen:
            continue
        seen.add(place)
        file = join(place, "go.mod")
        text = read_file(file)
        if text is None:
            continue
        with reading(file):
            modules[file] = parse_mod(text)
        waiting += _folders(place, modules[file])
        _add_sums(read_file, join(place, _SUM), sums)
    for file, found in {**works, **modules}.items():
        with reading(file):
            whole = bool(works) or not found.lists_all
        settings: dict[str, object] = {}
        if found.exclude:
            settings["exclude"] = sorted(found.exclude)
        if found.use:
            settings["use"] = sorted(found.use)
        if whole:
            settings["whole graph"] = [
                sorted(found.require),
                sorted(found.replace.items()),
            ]
        inputs.set(file, settings)
        replace = {**found.replace}
        for work in works.values():
            replace |= work.replace
        inputs.add(file, *_packages(found, replace, sums))
    return inputs


def _folders(place: str, found: ModFile) -> Iterator[str]:
    """Return the repository's folders whose go.mod a file brings in."""
    local = [path for path, version in found.replace.values() if not version]
    for path in (*found.use, *local):
        folder = inside(place, path)
        if folder is not None:
            yield folder


def _add_sums(read_file: Reader, file: str, sums: dict[Module, set[str]]) -> None:
    text = read_file(file)
    if text is not None:
        with reading(file):
            for module, hashes in parse_sum(text).items():
                sums.setdefault(module, set()).update(hashes)


def _packages(
    found: ModFile, replace: dict[Module, Module], sums: dict[Module, set[str]]
) -> Iterator[Package]:
    """Return the modules a file requires, and each of its replacements."""
    for name, version in found.require:
        module = (name, version)
        target = replace.get(module) or replace.get((name, ""))
        yield _package(module, target, sums)
    for module, target in found.replace.items():
        yield _package(module, target, sums)


def _package(
    module: Module, target: Module | None, sums: dict[Module, set[str]]
) -> Package:
    source = f"replaced by {' '.join(target)}" if target else ""
    hashes = frozenset(sums.get(target or module, ()))
    return Package(GO, *module, source, hashes)


def parse_sum(text: str) -> dict[Module, set[str]]:
    """Return the hashes of each module version of a go.sum, its go.mod's too."""
    sums: dict[Module, set[str]] = {}
    for line in text.split("\n"):
        fields = line.split()
        if not fields:
            continue
        if len(fields) != _SUM_FIELDS:
            raise ValueError("a line does not hold a module, a version, and a hash")
        name, version, digest = fields
        listed = version.removesuffix("/go.mod")
        kind = "zip" if listed == version else "go.mod"
        sums.setdefault((name, listed), set()).add(f"{kind} {digest}")
    return sums


def parse_mod(text: str) -> ModFile:
    """Return the lines of a go.mod or go.work that decide what is fetched."""
    found = ModFile()
    for verb, *fields in _statements(text):
        match verb, fields:
            case "go", [version]:
                found.go = version
            case "toolchain", [name]:
                found.toolchain = name
            case "require", [name, version]:
                found.require.add((name, version))
            case "exclude", [name, version]:
                found.exclude.add((name, version))
            case "use", [path]:
                found.use.add(path)
            case "replace", [name, "=>", new, *rest] if len(rest) <= 1:
                found.replace[name, ""] = (new, "".join(rest))
            case "replace", [name, version, "=>", new, *rest] if len(rest) <= 1:
                found.replace[name, version] = (new, "".join(rest))
            case (("go" | "require" | "exclude" | "use" | "replace"), _):
                raise ValueError(f"a {verb} line has an unexpected shape")
    return found


def retractions(text: str) -> list[tuple[str, str]]:
    """Return the first and last version of each range a go.mod takes back."""
    found = []
    for verb, *fields in _statements(text):
        match verb, fields:
            case "retract", [version]:
                found.append((version, version))
            case "retract", ["[", low, ",", high, "]"]:
                found.append((low, high))
            case "retract", _:
                raise ValueError("a retract line has an unexpected shape")
    return found


def _statements(text: str) -> Iterator[Line]:
    """Return each directive with its arguments, taking blocks apart."""
    block: str | None = None
    for line in text.split("\n"):
        tokens = _tokens(line)
        if not tokens:
            continue
        if block is not None:
            if tokens == [")"]:
                block = None
            else:
                yield (block, *tokens)
        elif tokens[1:] == ["("]:
            block = tokens[0]
        elif tokens[1:] != ["(", ")"]:
            if "(" in tokens and tokens[0] != "retract":
                raise ValueError("a block has an unexpected shape")
            yield tuple(tokens)
    if block is not None:
        raise ValueError("a block is not closed")


def _tokens(line: str) -> list[str]:
    tokens: list[str] = []
    position = 0
    while position < len(line):
        found = _TOKEN.match(line, position)
        if found is None:
            raise ValueError("a line holds text go.mod does not allow")
        position = found.end()
        if found[1]:
            break
        if found[2]:
            tokens.append(found[2][1:-1])
        elif found[3] or found[4]:
            tokens.append(found[0])
    return tokens

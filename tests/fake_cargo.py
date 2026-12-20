"""cargo in a fake sandbox, and what crates.io answers on the crates."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import tarfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import httpx2

from wonka.dependencies import crates
from wonka.lockfiles.model import PackageVersion
from wonka.toolchain import RUST, Toolchain

PUBLISHED = "2020-01-01T10:00:00Z"
_releases = crates.releases
_versions = crates.versions


def archive(files: dict[str, str]) -> bytes:
    """Return a crate's archive with these files."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as packed:
        for name, text in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(text.encode("utf-8"))
            packed.addfile(member, io.BytesIO(text.encode("utf-8")))
    # Without the time, so each call gives the same bytes and checksum.
    return gzip.compress(data.getvalue(), mtime=0)


@dataclass(frozen=True)
class Crate:
    """A crate; `files` are added to the archive beside its manifest's `extra`."""

    name: str
    version: str
    extra: str = ""
    files: tuple[str, ...] = ()

    @property
    def data(self) -> bytes:
        folder = f"{self.name}-{self.version}"
        manifest = f'[package]\nname = "{self.name}"\nversion = "{self.version}"\n'
        return archive(
            {f"{folder}/{name}": "" for name in self.files}
            | {f"{folder}/Cargo.toml": manifest + self.extra}
        )

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.data).hexdigest()

    @property
    def entry(self) -> str:
        return (
            f'\n[[package]]\nname = "{self.name}"\nversion = "{self.version}"\n'
            f'source = "{crates.SOURCE}"\nchecksum = "{self.checksum}"\n'
        )

    @property
    def asked(self) -> PackageVersion:
        return PackageVersion(RUST, self.name, self.version)


@dataclass
class FakeCrates:
    """crates.io, with `answers` by host and path; a number is a status."""

    answers: dict[str, bytes | int] = field(default_factory=dict)
    paths: list[str] = field(default_factory=list)

    def publish(self, crate: Crate, at: str | None = PUBLISHED, **changes: Any) -> None:
        entry = {
            "name": crate.name,
            "vers": crate.version,
            "deps": [],
            "cksum": crate.checksum,
            "yanked": False,
            "pubtime": at,
        } | changes
        index = f"index.crates.io{crates.index_path(crate.name)}"
        before = self.answers.get(index, b"")
        assert isinstance(before, bytes)
        self.answers[index] = before + json.dumps(entry).encode("utf-8") + b"\n"
        self.answers[archive_path(crate)] = crate.data

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = f"{request.url.host}{request.url.raw_path.decode('ascii')}"
        self.paths.append(path)
        answer = self.answers.get(path, 404)
        if isinstance(answer, int):
            return httpx2.Response(answer, headers={"location": "https://evil.example"})
        return httpx2.Response(200, content=answer)

    def releases(self, versions: Any) -> dict[Any, crates.Release | None]:
        return _releases(versions, httpx2.MockTransport(self))

    def versions(self, name: str) -> list[crates.Version]:
        return _versions(name, httpx2.MockTransport(self))


def archive_path(crate: Crate) -> str:
    version = crate.version.replace("+", "%2B")
    return f"static.crates.io/crates/{crate.name}/{crate.name}-{version}.crate"


@dataclass
class FakeCargo:
    """What a container with cargo does.

    `cargo add` writes the requests in Cargo.toml and locks `gains`, and
    `cargo update --precise` moves a crate to another version of `known`.
    `failures` holds a word of the command, or a variable's name, and the error
    it ends with, each used once.
    """

    gains: list[Crate] = field(default_factory=list)
    known: list[Crate] = field(default_factory=list)
    failures: list[tuple[str, str]] = field(default_factory=list)
    edit: Callable[[str], str] = str
    commands: list[list[str]] = field(default_factory=list)
    variables: list[dict[str, str]] = field(default_factory=list)
    seen: dict[str, str] = field(default_factory=dict)
    otherwise: Callable[..., CompletedProcess[str]] | None = None

    def __call__(
        self,
        folder: Path,
        image: str,
        command: list[str],
        toolchain: Toolchain,
        timeout: int,
    ) -> CompletedProcess[str]:
        if self.otherwise and folder.name != "resolving":
            return self.otherwise(folder, image, command, toolchain, timeout)
        start = command.index("cargo")
        assert command[0] == "env"
        variables = dict(item.split("=", 1) for item in command[1:start])
        self.variables.append(variables)
        command = command[start:]
        self.commands.append(command)
        if not self.seen:
            self.seen = {
                str(path.relative_to(folder)): path.read_text(encoding="utf-8")
                for path in sorted(folder.rglob("*"))
                if path.is_file()
            }
        for failure in self.failures:
            if failure[0] in (*command, *variables):
                self.failures.remove(failure)
                return CompletedProcess(command, 101, "", failure[1])
        directory = toolchain.directory(folder)
        lock = directory / "Cargo.lock"
        locked = lock.read_text(encoding="utf-8")
        if command[1] == "add":
            section = "dev-dependencies" if "--dev" in command else "dependencies"
            asked = [item for item in command[2:] if not item.startswith("--")]
            self._save(directory / "Cargo.toml", section, asked)
            locked += "".join(
                crate.entry for crate in self.gains if crate.entry not in locked
            )
        elif command[2].startswith("--precise="):
            name, _, old = command[3].partition("@")
            new = command[2].partition("=")[2]
            by_version = {
                item.version: item for item in self.known if item.name == name
            }
            locked = locked.replace(by_version[old].entry, by_version[new].entry)
        lock.write_text(locked, encoding="utf-8")
        return CompletedProcess(command, 0, "", "")

    def _save(self, path: Path, section: str, asked: Iterable[str]) -> None:
        text = path.read_text(encoding="utf-8")
        header = f"[{section}]\n"
        if header not in text:
            text += f"\n{header}"
        for item in asked:
            name, _, version = item.partition("@")
            value = f'"{version}"' if version else "{ workspace = true }"
            before, after = text.split(header, 1)
            own, following, rest = after.partition("\n[")
            own = re.sub(rf"^{name} = .*(\n|$)", "", own, flags=re.MULTILINE)
            text = f"{before}{header}{name} = {value}\n{own}{following}{rest}"
        path.write_text(self.edit(text), encoding="utf-8")

"""npm in a fake sandbox, and the registry's answers on what it locks."""

from __future__ import annotations

import json
from base64 import b64encode
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import httpx2

from wonka.dependencies import npm
from wonka.toolchain import Toolchain

PUBLISHED = "2020-01-01T10:00:00.000Z"
SHA1_HEX = "da39a3ee5e6b4b0d3255bfef95601890afd80709"
SHA1 = "sha1-2jmj7l5rSw0yVb/vlWAYkK/YBwk="
_releases = npm.releases


def sha512(text: str) -> str:
    return f"sha512-{b64encode(text.encode('utf-8')).decode('ascii')}"


@dataclass
class Release:
    """A version as npm locks it, `locked` adding to its entry or replacing it."""

    name: str
    version: str
    locked: dict[str, Any] = field(default_factory=dict)
    place: str = ""

    @property
    def url(self) -> str:
        base = self.name.rpartition("/")[2]
        return f"https://registry.npmjs.org/{self.name}/-/{base}-{self.version}.tgz"

    @property
    def location(self) -> str:
        return self.place or f"node_modules/{self.name}"

    def entry(self) -> dict[str, Any]:
        known = {
            "version": self.version,
            "resolved": self.url,
            "integrity": sha512(self.url),
        } | self.locked
        return {key: value for key, value in known.items() if value is not None}

    def manifest(self, **changes: Any) -> dict[str, Any]:
        return {
            "name": self.name,
            "version": self.version,
            "description": "@everyone",
            "dist": {
                "tarball": self.url,
                "integrity": sha512(self.url),
                "shasum": SHA1_HEX,
            },
        } | changes


@dataclass
class FakeNpmRegistry:
    """The registry, with `answers` by path; a number is a status."""

    answers: dict[str, Any] = field(default_factory=dict)
    paths: list[str] = field(default_factory=list)

    def publish(
        self, release: Release, at: str | None = PUBLISHED, **changes: Any
    ) -> None:
        document = self.answers.setdefault(
            release.name, {"name": release.name, "versions": {}, "time": {}}
        )
        manifest = release.manifest(**changes)
        # A publisher may put anything in a manifest.
        document["versions"][release.version] = manifest | {
            "time": {release.version: "1999-01-01T00:00:00.000Z"}
        }
        document["time"]["created"] = PUBLISHED
        if at:
            document["time"][release.version] = at
        self.answers[f"{release.name}/{release.version}"] = manifest

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = request.url.raw_path.decode("ascii").removeprefix("/")
        self.paths.append(path)
        answer = self.answers.get(path.replace("%40", "@").replace("%2F", "/"), 404)
        if isinstance(answer, int):
            return httpx2.Response(answer, headers={"location": "https://evil.example"})
        return httpx2.Response(200, json=answer)

    def releases(self, versions: Any) -> dict[Any, npm.Release | None]:
        return _releases(versions, httpx2.MockTransport(self))


@dataclass
class FakeNpm:
    """What a container with npm does: `npm install` locks `gains`.

    It saves the requests in package.json as they were asked for. `failures`
    holds a word of the command and the error it ends with, each used once.
    """

    gains: list[Release] = field(default_factory=list)
    failures: list[tuple[str, str]] = field(default_factory=list)
    commands: list[list[str]] = field(default_factory=list)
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
        self.commands.append(command)
        self.seen = {
            str(path.relative_to(folder)): path.read_text(encoding="utf-8")
            for path in sorted(folder.rglob("*"))
            if path.is_file()
        }
        for failure in self.failures:
            if failure[0] in command:
                self.failures.remove(failure)
                return CompletedProcess(command, 1, "", failure[1])
        directory = toolchain.directory(folder)
        lock = json.loads((directory / "package-lock.json").read_text("utf-8"))
        lock["packages"] |= {gain.location: gain.entry() for gain in self.gains}
        manifest = json.loads((directory / "package.json").read_text("utf-8"))
        section = "devDependencies" if "--save-dev" in command else "dependencies"
        for wanted in command[command.index("--") + 1 :]:
            name, _, version = (
                wanted.rpartition("@") if "@" in wanted[1:] else ("",) * 3
            )
            manifest.setdefault(section, {})[name or wanted] = version or "*"
        (directory / "package-lock.json").write_text(text(lock), encoding="utf-8")
        (directory / "package.json").write_text(text(manifest), encoding="utf-8")
        return CompletedProcess(command, 0, "", "")


def text(data: dict[str, Any]) -> str:
    return json.dumps(data, indent=2) + "\n"

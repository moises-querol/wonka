"""uv in a fake sandbox, and PyPI's answers on what it locks."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import httpx2

from wonka.dependencies import pypi
from wonka.toolchain import Toolchain

UPLOADED = "2020-01-01T10:00:00.000000Z"
_releases = pypi.releases


@dataclass
class Pin:
    """A package as uv locks it, with a wheel, an sdist, or both."""

    name: str
    version: str
    files: tuple[str, ...] = ("py3-none-any.whl",)
    index: str = "https://pypi.org/simple"
    host: str = "https://files.pythonhosted.org"
    uploaded: str = UPLOADED
    # The package without a wheel that needs this one, as only its build tells.
    needed_by: str = ""

    @property
    def has_wheel(self) -> bool:
        return any(file.endswith(".whl") for file in self.files)

    def url(self, file: str) -> str:
        return f"{self.host}/packages/{self.name}-{self.version}-{file}"

    def entry(self) -> str:
        """Return its part of a `uv.lock`."""
        text = (
            f'\n[[package]]\nname = "{self.name}"\nversion = "{self.version}"\n'
            f'source = {{ registry = "{self.index}" }}\n'
        )
        wheels = []
        for file in self.files:
            place = (
                f'{{ url = "{self.url(file)}", hash = "sha256:{sha256(self.url(file))}"'
                f', size = 1, upload-time = "{self.uploaded}" }}'
            )
            if file.endswith(".whl"):
                wheels.append(f"    {place},\n")
            else:
                text += f"sdist = {place}\n"
        return text + (f"wheels = [\n{''.join(wheels)}]\n" if wheels else "")

    def listed(self, **changes: Any) -> dict[str, Any]:
        """Return PyPI's answer, with `changes` to its first file."""
        files = [
            {
                "url": self.url(file),
                "digests": {"md5": "x", "sha256": sha256(self.url(file))},
                "upload_time_iso_8601": self.uploaded,
                "yanked": False,
            }
            for file in self.files
        ]
        files[0] |= changes
        return {"info": {"summary": "@everyone"}, "urls": files}


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class FakePypi:
    """PyPI, with `answers` by `<name>/<version>`; a number is a status."""

    answers: dict[str, dict[str, Any] | int] = field(default_factory=dict)
    paths: list[str] = field(default_factory=list)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.paths.append(request.url.path)
        key = request.url.path.removeprefix("/pypi/").removesuffix("/json")
        answer = self.answers.get(key, 404)
        if isinstance(answer, int):
            return httpx2.Response(answer, headers={"location": "https://evil.example"})
        return httpx2.Response(200, json=answer)

    def releases(self, versions: Any) -> dict[Any, pypi.Release | None]:
        return _releases(versions, httpx2.MockTransport(self))


@dataclass
class FakeUv:
    """What a container with uv does: `uv add` locks `gains` and edits the manifest.

    `failures` maps the words that a command must hold to the error it ends
    with, each used once. As uv does, it locks a package without a wheel only
    when that package may be built, and builds it only for `uv pip install`.
    """

    gains: list[Pin] = field(default_factory=list)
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
            words, error = failure
            if words in " ".join(command):
                self.failures.remove(failure)
                return CompletedProcess(command, 1, "", error)
        directory = toolchain.directory(folder)
        if command[1] == "add":
            lock = directory / "uv.lock"
            text = lock.read_text(encoding="utf-8")
            told = (directory / "pyproject.toml").read_text(encoding="utf-8")
            gains = [
                pin
                for pin in self.gains
                if not pin.needed_by or f'requires-dist = ["{pin.name}"]' in told
            ]
            for pin in gains:
                allowed = f"--no-binary-package={pin.name}" in command
                if not pin.has_wheel and not allowed:
                    return CompletedProcess(
                        command, 1, "", f"hint: Wheels are required for `{pin.name}`"
                    )
            added = [pin.entry() for pin in gains if pin.entry() not in text]
            lock.write_text(text + "".join(added), encoding="utf-8")
            manifest = directory / "pyproject.toml"
            if manifest.exists():
                wanted = " ".join(command[command.index("--") + 1 :])
                manifest.write_text(
                    f"{manifest.read_text(encoding='utf-8')}# {wanted}\n",
                    encoding="utf-8",
                )
        if command[1] == "pip":
            (name,) = [
                word.removeprefix("--no-binary=")
                for word in command
                if word.startswith("--no-binary=")
            ]
            metadata = directory / "built" / f"{name}-1.dist-info" / "METADATA"
            metadata.parent.mkdir(parents=True)
            needs = [pin.name for pin in self.gains if pin.needed_by == name]
            metadata.write_text(
                "".join(f"Requires-Dist: {needed}\n" for needed in needs)
                + "\nRequires-Dist: not-a-header\n",
                encoding="utf-8",
            )
        return CompletedProcess(command, 0, "", "")

"""Go in a fake sandbox, and what its public services answer on the modules."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import httpx2

from wonka.dependencies import goproxy
from wonka.toolchain import Toolchain

COMMITTED = datetime(2020, 1, 1, 10, tzinfo=UTC)
# The number the log gives a version long before any day a test looks at.
LONG_AGO = 5
# The log grows by this many versions a day in the tests.
PER_DAY = 1000
_releases = goproxy.releases
_newest = goproxy.newest


@dataclass(frozen=True)
class Module:
    name: str
    version: str

    @property
    def sums(self) -> str:
        return (
            f"{self.name} {self.version} h1:{self.name}zip=\n"
            f"{self.name} {self.version}/go.mod h1:{self.name}mod=\n"
        )

    @property
    def hashes(self) -> frozenset[str]:
        return frozenset({f"zip h1:{self.name}zip=", f"go.mod h1:{self.name}mod="})


@dataclass
class FakeGoServices:
    """The proxy, the checksum database, and the index.

    `answers` holds a text, or a status, by the host and path. The index names
    one version for the time asked for, whose number in the log grows with it.
    """

    answers: dict[str, str | int] = field(default_factory=dict)
    paths: list[str] = field(default_factory=list)

    def publish(
        self,
        module: Module,
        committed: datetime = COMMITTED,
        number: int = LONG_AGO,
        mod: str = "",
    ) -> None:
        name, version = module.name, module.version
        listed = self.answers.get(f"proxy.golang.org/{name}/@v/list", "")
        info = json.dumps({"Version": version, "Time": committed.isoformat()})
        self.answers |= {
            f"proxy.golang.org/{name}/@v/list": f"{listed}{version}\n",
            f"proxy.golang.org/{name}/@v/{version}.info": info,
            f"proxy.golang.org/{name}/@v/{version}.mod": f"module {name}\n{mod}",
            f"sum.golang.org/lookup/{name}@{version}": (
                f"{number}\n{module.sums}\ngo.sum database tree\n123\n"
            ),
        }

    def number(self, time: datetime) -> int:
        """Return the log's number at a time."""
        return int((time - COMMITTED).total_seconds() / 86400 * PER_DAY)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        path = f"{request.url.host}{request.url.raw_path.decode('ascii')}"
        self.paths.append(path)
        answer = self.answers.get(path)
        if answer is None:
            answer = self._counted(request, path)
        if isinstance(answer, int):
            return httpx2.Response(answer, headers={"location": "https://evil.example"})
        return httpx2.Response(200, text=answer)

    def _counted(self, request: httpx2.Request, path: str) -> str | int:
        if request.url.host == "index.golang.org":
            since = datetime.fromisoformat(request.url.params["since"])
            entry = {
                "Path": "example.com/seen",
                "Version": f"v0.0.{self.number(since)}",
            }
            return json.dumps(entry) + "\n"
        _, seen, number = path.partition("sum.golang.org/lookup/example.com/seen@v0.0.")
        if seen:
            return f"{number}\n{Module('example.com/seen', f'v0.0.{number}').sums}"
        return 404

    def releases(
        self, versions: Any, min_age_days: int
    ) -> dict[Any, goproxy.Release | None]:
        return _releases(versions, min_age_days, httpx2.MockTransport(self))

    def newest(self, name: str, min_age_days: int) -> str:
        return _newest(name, min_age_days, httpx2.MockTransport(self))


@dataclass
class FakeGo:
    """What a container with Go does.

    `go get` requires what it is asked for and `gains`, marked as indirect, and
    then applies `edit` to go.mod. `go mod download all` adds the hashes of all
    of them, and `go list` names `needs` too. `failure` is what `go get` ends
    with.
    """

    gains: list[Module] = field(default_factory=list)
    needs: list[Module] = field(default_factory=list)
    edit: Callable[[str], str] = str
    failure: str = ""
    commands: list[list[str]] = field(default_factory=list)
    variables: dict[str, str] = field(default_factory=dict)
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
        start = command.index("go")
        assert command[0] == "env"
        self.variables = dict(item.split("=", 1) for item in command[1:start])
        command = command[start:]
        self.commands.append(command)
        directory = toolchain.directory(folder)
        match command[1]:
            case "get":
                if not self.seen:
                    self.seen = {
                        str(path.relative_to(folder)): path.read_text(encoding="utf-8")
                        for path in sorted(folder.rglob("*"))
                        if path.is_file()
                    }
                if self.failure:
                    return CompletedProcess(command, 1, "", self.failure)
                asked = [Module(*item.split("@")) for item in command[3:]]
                self._require(directory / "go.mod", [*asked, *self.gains])
            case "mod":
                sums = directory / "go.sum"
                known = sums.read_text(encoding="utf-8") if sums.exists() else ""
                for module in required(directory):
                    if module.sums not in known:
                        known += module.sums
                sums.write_text(known, encoding="utf-8")
            case "list":
                found = [*required(directory), *self.needs]
                lines = [f"{module.name} {module.version}" for module in found]
                return CompletedProcess(
                    command, 0, "\n".join(["example.com/app ", "", *lines]), ""
                )
        return CompletedProcess(command, 0, "", "")

    def _require(self, path: Path, modules: Iterable[Module]) -> None:
        lines = path.read_text(encoding="utf-8").splitlines()
        for module in modules:
            start = f"require {module.name} "
            place = next(
                (at for at, line in enumerate(lines) if line.startswith(start)), None
            )
            if place is None:
                lines.append(f"{start}{module.version} // indirect")
            else:
                _, _, mark = lines[place].partition(" //")
                lines[place] = f"{start}{module.version}{mark and f' //{mark}'}"
        path.write_text(self.edit("\n".join(lines) + "\n"), encoding="utf-8")


def required(directory: Path) -> list[Module]:
    """Return what the fake's go.mod requires, one line each."""
    lines = (directory / "go.mod").read_text(encoding="utf-8").splitlines()
    return [Module(*line.split()[1:3]) for line in lines if line.startswith("require ")]

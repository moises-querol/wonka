"""A package registry, its resolver, and OSV, faked for the tests on approvals."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence, Set
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fake_github import FakeGitHub
from helpers import (
    FakeAgentRuns,
    Step,
    StoredPlan,
    config_file,
    read_log,
    verdict,
    writes,
)

from wonka import cli
from wonka.dependencies.checks import Resolved
from wonka.dependencies.osv import OsvError, Report
from wonka.dependencies.resolution import Request, Resolution
from wonka.dependencies.resolver import RESOLVERS
from wonka.git import Comment
from wonka.lockfiles.model import Package, Reader, parse_toml
from wonka.lockfiles.python import parse_lock
from wonka.toolchain import PYTHON, Toolchain
from wonka.work import status

LONG_AGO = datetime(2020, 1, 1, tzinfo=UTC)
NEEDS_HTTPX = (
    "# Plan\n\n## Dependencies\n\n### httpx\nVersion: >=0.28\nFolder: .\n"
    "Use: runtime\nReason: The standard library has no HTTP/2 client.\n\n"
    "## Steps\n1. Add it.\n\n## Acceptance criteria\n\n- The feature works\n"
)
HTTPX, H11 = {"httpx": "0.28.1"}, {"h11": "0.16.0"}


def locked(name: str, version: str, digest: str = "") -> str:
    """Return the entry of a uv.lock for a package with one wheel."""
    digest = digest or f"{name}{version}"
    return (
        f'\n[[package]]\nname = "{name}"\nversion = "{version}"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        f'wheels = [{{ url = "https://files.example/{name}-{version}.whl", '
        f'hash = "sha256:{digest}" }}]\n'
    )


def package(name: str, version: str) -> Package:
    (found,) = parse_lock(parse_toml(locked(name, version)))[0]
    return found


def report(name: str, version: str, report_id: str, **facts: Any) -> Report:
    return Report(
        package(name, version).package_version,
        report_id,
        **{"aliases": frozenset(), "malware": False, "severity": "high"} | facts,
    )


@dataclass
class FakeRegistry:
    """Resolves any request to `versions`, and answers for OSV.

    `facts` replaces facts by package name, `digests` the hash of a name, and
    `entries` its whole entry in the lock file.
    """

    versions: dict[str, str] = field(default_factory=lambda: {**HTTPX, **H11})
    facts: dict[str, dict[str, Any]] = field(default_factory=dict)
    digests: dict[str, str] = field(default_factory=dict)
    entries: dict[str, str] = field(default_factory=dict)
    reports: list[Report] = field(default_factory=list)
    outage: bool = False
    resolved: list[list[Request]] = field(default_factory=list)
    asked: list[list[str]] = field(default_factory=list)

    def resolve(
        self,
        base: Reader,
        toolchain: Toolchain,
        requests: Sequence[Request],
        folder: Path,
        builds: Set[str] = frozenset(),
    ) -> Resolution:
        self.resolved.append(list(requests))
        path = "uv.lock" if toolchain.folder == "." else f"{toolchain.folder}/uv.lock"
        before = base(path) or "version = 1\n"
        entries = [
            self.entries.get(name) or locked(name, version, self.digests.get(name, ""))
            for name, version in self.versions.items()
        ]
        text = before + "".join(entry for entry in entries if entry not in before)
        old, new = (parse_lock(parse_toml(lock))[0] for lock in (before, text))
        facts = [
            Resolved(
                item,
                **{
                    "released": LONG_AGO,
                    "from_public_registry": True,
                    "hash_verified": True,
                    "has_wheel": True,
                    "runs_code": False,
                }
                | self.facts.get(item.name, {}),
            )
            for item in new - old
        ]
        return Resolution({path: text}, facts)

    def known_reports(self, packages: Iterable[Package]) -> list[Report]:
        asked = [item.package_version for item in packages]
        self.asked.append([f"{item.name} {item.version}" for item in asked])
        if self.outage:
            raise OsvError("OSV could not check the packages: it answered 503.")
        return [item for item in self.reports if item.package in asked]


def register(registry: FakeRegistry, monkeypatch: Any) -> None:
    """Have Wonka resolve Python packages with the fake, and ask it for reports."""
    monkeypatch.setitem(RESOLVERS, PYTHON, registry.resolve)
    monkeypatch.setattr(
        "wonka.apply.dependencies.known_reports", registry.known_reports
    )


BASE = "version = 1\n"
APPROVED = BASE + locked("httpx", "0.28.1") + locked("h11", "0.16.0")
SHOWN_AT = "2026-01-01T00:00:00Z"
LATER = "2026-01-01T00:00:01Z"
MUCH_LATER = "2026-02-01T00:00:00Z"
GHSA = "GHSA-aaaa-bbbb-cccc"
OTHER = "GHSA-dddd-eeee-ffff"


def work() -> int:
    return cli.main(["work", "acme/widgets"])


def says(
    github: FakeGitHub,
    identifier: int,
    body: str,
    at: str = LATER,
    association: str = "OWNER",
    author: str = "maintainer",
) -> None:
    github.on_issue.append(
        Comment(
            identifier,
            "conversation",
            author,
            association,
            body,
            at,
            bot=author.endswith("[bot]"),
            created_at=at,
        )
    )


def implements(agent_runs: FakeAgentRuns, step: Step | None = None) -> None:
    agent_runs.script += [
        step or writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]


def outcome(plan: StoredPlan) -> tuple[str, str]:
    """The last command and what became of it."""
    entry = read_log(plan)["commands"][-1]
    return entry["command"], entry["outcome"]


def replied(github: FakeGitHub) -> str:
    return next(
        body
        for _, body in reversed(github.posted.values())
        if status.STATUS_MARKER not in body
    )


def approved(plan: StoredPlan) -> bool:
    return "approved" in read_log(plan)["dependencies"]


def dependency_settings(text: str) -> None:
    """Replace the `[dependencies]` table, leaving `[github]` the file's last."""
    path = config_file()
    config = re.sub(
        r"\n\[dependencies\]\n.*?\n(?=\n\[|\Z)",
        "",
        path.read_text(encoding="utf-8"),
        flags=re.DOTALL,
    )
    before, github, after = config.rpartition("\n[github]\n")
    table = f"\n[dependencies]\n{text}\n"
    path.write_text(f"{before}{table}{github}{after}", encoding="utf-8")

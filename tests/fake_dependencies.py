"""A package registry, its resolver, and OSV, faked for the tests on approvals."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from wonka.dependencies.checks import Resolved
from wonka.dependencies.osv import OsvError, Report
from wonka.dependencies.resolver import RESOLVERS, Request, Resolution
from wonka.lockfiles.model import Package, Reader, parse_toml
from wonka.lockfiles.python import parse_lock
from wonka.toolchain import PYTHON, Toolchain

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

    `facts` replaces facts by package name, and `digests` the hash of a name.
    """

    versions: dict[str, str] = field(default_factory=lambda: {**HTTPX, **H11})
    facts: dict[str, dict[str, Any]] = field(default_factory=dict)
    digests: dict[str, str] = field(default_factory=dict)
    reports: list[Report] = field(default_factory=list)
    outage: bool = False
    resolved: list[list[Request]] = field(default_factory=list)
    asked: list[list[str]] = field(default_factory=list)

    def resolve(
        self, base: Reader, toolchain: Toolchain, requests: Sequence[Request]
    ) -> Resolution:
        self.resolved.append(list(requests))
        path = "uv.lock" if toolchain.folder == "." else f"{toolchain.folder}/uv.lock"
        before = base(path) or "version = 1\n"
        entries = [
            locked(name, version, self.digests.get(name, ""))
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

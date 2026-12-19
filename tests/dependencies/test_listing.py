"""What people read of packages they approve, however hostile its names are."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fake_dependencies import LONG_AGO, package, report

from wonka.config import DependencySettings
from wonka.dependencies.listing import (
    code,
    hash_shown,
    listing,
    pull_request_section,
)
from wonka.dependencies.record import list_key, report_records
from wonka.lockfiles.model import Package
from wonka.workspace.log import DependencyRecord, LogFields, PackageRecord

NOW = datetime(2026, 1, 1, tzinfo=UTC)
HOSTILE = "`@acme/all` | [x](https://evil.example)\n\n# <img src=x>"


def entry(item: Package, **fields: object) -> PackageRecord:
    record: dict[str, object] = {
        "file": "uv.lock",
        "ecosystem": item.ecosystem,
        "name": item.name,
        "version": item.version,
        "source": item.source,
        "hashes": sorted(item.hashes),
        "earlier": [],
        "named_by": "plan",
        "released": LONG_AGO.isoformat(),
        "from_public_registry": True,
        "hash_verified": True,
        "has_wheel": True,
        "runs_code": False,
        "withdrawn": False,
        "needs_build": False,
    }
    return record | fields  # type: ignore[return-value]


def record(*packages: PackageRecord, **fields: object) -> DependencyRecord:
    found: dict[str, object] = {
        "requests": "",
        "inputs": {},
        "files": {},
        "packages": list(packages),
        "reports": [],
        "osv_error": None,
    }
    return found | fields  # type: ignore[return-value]


def outside_code(text: str) -> str:
    return re.sub(r"`[^`\n]*`", "", text)


def test_hostile_text_stays_inside_code_spans() -> None:
    item = Package("python", HOSTILE, HOSTILE, HOSTILE, frozenset({HOSTILE, "a"}))
    found = record(
        entry(item, file=HOSTILE, earlier=[HOSTILE]),
        osv_error=f"OSV cannot check {HOSTILE}",
    )

    text = listing({}, found, DependencySettings(), NOW).text

    left = outside_code(text)
    assert "@" not in left
    assert "evil" not in left
    assert "<img" not in left
    assert "acme" in text
    (row,) = [line for line in text.splitlines() if "acme" in line and line[0] == "|"]
    assert row.count("|") == 9


def test_two_different_texts_never_look_the_same() -> None:
    texts = ["a`b", "a\\x60b", "a|b", "a\\x7cb", "a\nb", "a\\nb", "\u0430b", "ab"]

    assert len({code(text) for text in texts}) == len(texts)


def test_several_hashes_are_shown_as_one_that_changes_with_any() -> None:
    item = replace(package("httpx", "1.0"), hashes=frozenset({"one", "two"}))

    shown = hash_shown(item)

    assert shown.endswith(" of 2 hashes")
    assert shown != hash_shown(replace(item, hashes=frozenset({"one", "three"})))


def test_an_update_names_the_earlier_version() -> None:
    found = record(entry(package("httpx", "1.0"), earlier=["0.9"]))

    assert "update of `0.9`" in listing({}, found, DependencySettings(), NOW).text


def test_one_command_accepts_every_failure_shown() -> None:
    found = record(
        entry(package("httpx", "1.0"), released=None),
        reports=report_records([report("httpx", "1.0", "GHSA-aaaa")]),
    )

    shown = listing({}, found, DependencySettings(), NOW)

    assert not shown.approvable
    assert "```text\n/wonka allow bad_date GHSA-aaaa\n```" in shown.text
    assert [(item["check"], item["report"]) for item in shown.failed] == [
        ("bad_date", None),
        ("vulnerability", "GHSA-aaaa"),
    ]


@pytest.mark.parametrize(
    "change",
    [
        {"version": "2.0"},
        {"source": "elsewhere"},
        {"hashes": ["sha256:other"]},
        {"file": "api/uv.lock"},
    ],
)
def test_any_change_of_a_package_makes_another_list(change: dict[str, object]) -> None:
    item = package("httpx", "1.0")

    assert list_key(record(entry(item))) != list_key(record(entry(item, **change)))


def test_the_pull_request_lists_updates_and_only_exemptions_of_its_packages() -> None:
    def exemption(version: str) -> dict[str, str]:
        return {
            "ecosystem": "python",
            "name": "httpx",
            "version": version,
            "package": package("httpx", version).digest,
            "check": "vulnerability",
            "report": "GHSA-aaaa",
        }

    allow = {
        "comment": 5,
        "by": "ana",
        "at": "2026-01-02T03:04:05Z",
        "approved": True,
        "packages": [],
        "exemptions": [exemption("1.0"), exemption("0.5")],
    }
    found = record(
        entry(package("httpx", "1.0"), earlier=["0.9"]), approved=0, written=True
    )
    log: LogFields = {"dependencies": found, "decisions": [allow]}  # type: ignore[list-item]

    assert pull_request_section(log) == (
        "## Dependencies\n\n"
        "- `httpx` `1.0` in `uv.lock`: updated from `0.9`, approved by `ana` on "
        "2026-01-02\n\nFailed checks a person accepted:\n\n"
        "- [`GHSA-aaaa`](https://osv.dev/vulnerability/GHSA-aaaa) on `httpx` `1.0`: "
        "accepted by `ana` on 2026-01-02"
    )

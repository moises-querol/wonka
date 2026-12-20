"""The npm registry's answers are untrusted, and a missing one is not an error."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fake_npm import SHA1, FakeNpmRegistry, Release, sha512

from wonka.dependencies import npm
from wonka.lockfiles.model import PackageVersion
from wonka.toolchain import NODE

TYPES = Release("@types/node", "22.0.0")
MS = Release("ms", "2.1.2")


def version(release: Release) -> PackageVersion:
    return PackageVersion(NODE, release.name, release.version)


def only(registry: FakeNpmRegistry, release: Release = MS) -> npm.Release | None:
    (found,) = registry.releases([version(release)]).values()
    return found


def test_a_release_is_its_hashes_address_time_and_scripts() -> None:
    registry = FakeNpmRegistry()
    registry.publish(TYPES)

    assert only(registry, TYPES) == npm.Release(
        frozenset({sha512(TYPES.url), SHA1}),
        TYPES.url,
        datetime(2020, 1, 1, 10, tzinfo=UTC),
        runs_code=False,
    )
    # A scoped name is one part of the address.
    assert registry.paths == ["%40types%2Fnode", "%40types%2Fnode/22.0.0"]


def test_a_package_is_asked_for_once_for_all_its_versions() -> None:
    other = Release("ms", "2.1.3")
    registry = FakeNpmRegistry()
    registry.publish(MS)
    registry.publish(other, at="2021-01-01T00:00:00Z")

    found = registry.releases([version(MS), version(other), version(MS)])

    assert registry.paths.count("ms") == 1
    published = [item.published for item in found.values() if item]
    assert [time and time.year for time in published] == [2020, 2021]


@pytest.mark.parametrize(
    ("changes", "runs_code"),
    [
        ({"scripts": {"preinstall": "x"}}, True),
        ({"scripts": {"install": "node-gyp rebuild"}}, True),
        ({"scripts": {"postinstall": "x"}}, True),
        ({"scripts": {"test": "x", "prepare": "x"}}, False),
        ({"scripts": None}, False),
        ({"scripts": "x"}, None),
        ({"gypfile": True}, True),
        ({"hasInstallScript": True}, True),
    ],
)
def test_what_runs_at_an_install(
    changes: dict[str, Any], runs_code: bool | None
) -> None:
    registry = FakeNpmRegistry()
    registry.publish(MS, **changes)

    found = only(registry)

    assert found is not None
    assert found.runs_code is runs_code


def test_a_version_the_registry_does_not_have() -> None:
    assert only(FakeNpmRegistry()) == npm.Release()


def test_a_version_that_was_taken_back() -> None:
    registry = FakeNpmRegistry()
    registry.publish(MS)
    del registry.answers["ms/2.1.2"]

    assert only(registry) == npm.Release(unpublished=True)


@pytest.mark.parametrize("path", ["ms", "ms/2.1.2"])
@pytest.mark.parametrize("answer", [500, 403, 302, {"time": "x"}, {"dist": "x"}])
def test_no_usable_answer_is_none_and_leaves_the_others(path: str, answer: Any) -> None:
    registry = FakeNpmRegistry()
    registry.publish(MS)
    registry.publish(TYPES)
    registry.answers[path] = answer

    found = registry.releases([version(MS), version(TYPES)])

    assert found[version(MS)] is None
    assert found[version(TYPES)]


@pytest.mark.parametrize(
    "dist",
    [
        {"integrity": sha512("x")},
        {"tarball": MS.url, "integrity": 3},
        {"tarball": MS.url, "shasum": "not hexadecimal"},
        {"tarball": MS.url, "shasum": "é"},
    ],
)
def test_a_malformed_release_is_no_answer(dist: dict[str, Any]) -> None:
    registry = FakeNpmRegistry()
    registry.publish(MS, dist=dist)

    assert only(registry) is None


@pytest.mark.parametrize("time", [None, "yesterday"])
def test_a_time_that_is_missing_or_unreadable_is_unknown(time: str | None) -> None:
    registry = FakeNpmRegistry()
    registry.publish(MS, at=time)

    found = only(registry)

    assert found is not None
    assert found.published is None


def test_a_document_that_is_too_large_is_no_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = FakeNpmRegistry()
    registry.publish(MS)
    monkeypatch.setattr(npm, "_MAX_DOCUMENT_BYTES", 10)

    assert only(registry) is None


def test_names_cannot_leave_their_place_in_the_address() -> None:
    registry = FakeNpmRegistry()

    registry.releases([PackageVersion(NODE, "../x?y=", "1/../2")])

    assert registry.paths == ["..%2Fx%3Fy%3D", "..%2Fx%3Fy%3D/1%2F..%2F2"]


@pytest.mark.parametrize(
    ("url", "hosted"),
    [
        (MS.url, True),
        (MS.url.replace("https", "http"), False),
        (MS.url.replace("npmjs.org", "npmjs.org.evil.example"), False),
        (MS.url.replace("https://", "https://user@"), False),
        ("bundled in its parent", False),
        ("", False),
    ],
)
def test_only_the_registry_itself_counts(url: str, hosted: bool) -> None:
    assert npm.is_hosted(url) is hosted

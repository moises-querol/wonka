"""What crates.io answers is untrusted, and a missing answer is no error."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Any

import pytest
from fake_cargo import Crate, FakeCrates, archive, archive_path

from wonka.dependencies import crates

SERDE = Crate("serde", "1.0.200")


def only(registry: FakeCrates, crate: Crate = SERDE) -> crates.Release | None:
    return registry.releases([crate.asked])[crate.asked]


@pytest.fixture
def registry() -> FakeCrates:
    fake = FakeCrates()
    fake.publish(SERDE)
    return fake


def test_a_release_is_its_checksum_date_and_code(registry: FakeCrates) -> None:
    registry.publish(Crate("serde", "1.0.201"))

    assert only(registry) == crates.Release(
        SERDE.checksum,
        datetime(2020, 1, 1, 10, tzinfo=UTC),
        yanked=False,
        runs_code=False,
    )
    assert registry.paths == ["index.crates.io/se/rd/serde", archive_path(SERDE)]


@pytest.mark.parametrize(
    ("name", "path"),
    [
        ("a", "/1/a"),
        ("cc", "/2/cc"),
        ("cfg", "/3/c/cfg"),
        ("syn2", "/sy/n2/syn2"),
        ("Inflector", "/in/fl/inflector"),
    ],
)
def test_the_index_has_folders_by_the_start_of_a_name(name: str, path: str) -> None:
    assert crates.index_path(name) == path


def test_a_version_with_build_metadata(registry: FakeCrates) -> None:
    crate = Crate("libgit2-sys", "0.17.0+1.8.1")
    registry.publish(crate)

    release = only(registry, crate)

    assert release is not None
    assert release.checksum == crate.checksum
    assert "0.17.0%2B1.8.1.crate" in registry.paths[-1]


@pytest.mark.parametrize(
    ("extra", "files", "expected"),
    [
        ("", (), False),
        ("", ("build.rs",), True),
        ("", ("./build.rs",), True),
        ("", ("src/build.rs",), False),
        ('build = "make.rs"\n', ("make.rs",), True),
        ("build = true\n", (), True),
        ("build = false\n", ("build.rs",), False),
        ("[lib]\nproc-macro = true\n", (), True),
        ("[lib]\nproc_macro = true\n", (), True),
        ('[lib]\ncrate-type = ["proc-macro"]\n', (), True),
        ('[lib]\ncrate-type = ["cdylib"]\n', (), False),
        ("lib = 3\n[lib\n", (), None),
        ("[lib]\ncrate-type = 3\n", (), None),
    ],
)
def test_what_runs_when_a_crate_is_compiled(
    registry: FakeCrates, extra: str, files: tuple[str, ...], expected: bool | None
) -> None:
    crate = Crate("odd", "1.0.0", extra, files)
    registry.publish(crate)

    release = only(registry, crate)

    assert release is not None
    assert release.runs_code is expected


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not an archive",
        archive({})[:-9],
        archive({"other-1.0.0/Cargo.toml": "[package]\n"}),
        archive({"odd-1.0.0/Cargo.toml": "a", "odd-1.0.0/./Cargo.toml": "b"}),
        archive({"odd-1.0.0/Cargo.toml": "\x00"}),
    ],
)
def test_an_archive_that_says_nothing_is_unknown(data: bytes) -> None:
    assert crates.runs_code(data, "odd-1.0.0") is None


@pytest.mark.parametrize("limit", ["_MAX_UNPACKED_BYTES", "_MAX_FILES"])
def test_an_archive_that_unpacks_to_too_much_is_unknown(
    monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setattr(crates, limit, 1)
    data = archive({"odd-1.0.0/a": "x" * 100, "odd-1.0.0/Cargo.toml": ""})

    assert crates.runs_code(data, "odd-1.0.0") is None


def test_another_archive_than_the_index_says_is_not_read(registry: FakeCrates) -> None:
    other = Crate("serde", "1.0.200", files=("build.rs",))
    registry.answers[archive_path(SERDE)] = other.data

    release = only(registry)

    assert release is not None
    assert release.checksum == ""
    assert release.runs_code is None


def test_a_crate_or_version_crates_io_does_not_have(registry: FakeCrates) -> None:
    assert only(registry, Crate("serde", "9.0.0")) == crates.Release()
    assert only(registry, Crate("none", "9.0.0")) == crates.Release()
    with pytest.raises(crates.CratesError, match=r"crates\.io has no crate none"):
        registry.versions("none")


def test_a_name_in_other_capitals_is_another_crate(registry: FakeCrates) -> None:
    with pytest.raises(crates.CratesError, match="has no crate Serde"):
        registry.versions("Serde")


@pytest.mark.parametrize(
    "changes",
    [
        {"yanked": "no"},
        {"cksum": None},
        {"vers": "one"},
        {"pubtime": "yesterday"},
        {"pubtime": "2020-01-01T10:00:00"},
        {"pubtime": 3},
    ],
)
def test_a_line_of_the_index_that_is_wrong_is_unknown(
    registry: FakeCrates, changes: dict[str, Any]
) -> None:
    registry.publish(Crate("serde", "1.0.201"), **changes)

    assert only(registry) is None


@pytest.mark.parametrize("answer", [b"<html>", b"[]\n", b"\xff", 302, 403])
def test_an_index_that_does_not_answer_is_unknown(
    registry: FakeCrates, answer: bytes | int, caplog: pytest.LogCaptureFixture
) -> None:
    registry.answers["index.crates.io/se/rd/serde"] = answer

    assert only(registry) is None
    assert "evil" not in caplog.text
    assert "html" not in caplog.text


def test_archives_that_do_not_answer_leave_a_release_unknown(
    registry: FakeCrates,
) -> None:
    registry.answers[archive_path(SERDE)] = 403

    assert only(registry) is None


def test_a_version_without_a_date(registry: FakeCrates) -> None:
    crate = Crate("odd", "1.0.0")
    registry.publish(crate, at=None)

    release = only(registry, crate)

    assert release is not None
    assert release.published is None
    assert release.checksum == hashlib.sha256(crate.data).hexdigest()

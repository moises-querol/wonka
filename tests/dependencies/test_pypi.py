"""PyPI's answers are untrusted, and one it does not give is not an error."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fake_uv import FakePypi, Pin, sha256

from wonka.dependencies.pypi import File, is_hosted
from wonka.lockfiles.model import PackageVersion
from wonka.toolchain import PYTHON

HTTPX = PackageVersion(PYTHON, "httpx", "0.28.1")
PIN = Pin("httpx", "0.28.1")
(URL,) = [PIN.url(file) for file in PIN.files]


def test_a_release_is_its_files_and_none_of_its_text() -> None:
    fake = FakePypi({"httpx/0.28.1": PIN.listed(yanked=True)})

    assert fake.releases([HTTPX, HTTPX]) == {
        HTTPX: {
            URL: File(sha256(URL), datetime(2020, 1, 1, 10, tzinfo=UTC), yanked=True)
        }
    }
    assert fake.paths == ["/pypi/httpx/0.28.1/json"]


def test_a_release_pypi_does_not_have_has_no_files() -> None:
    assert FakePypi().releases([HTTPX]) == {HTTPX: {}}


@pytest.mark.parametrize("answer", [500, 403, 302, {"urls": "x"}, {"urls": ["x"]}])
def test_no_usable_answer_is_none_and_leaves_the_others(
    answer: dict[str, Any] | int,
) -> None:
    other = PackageVersion(PYTHON, "h11", "0.16.0")
    fake = FakePypi({"httpx/0.28.1": answer, "h11/0.16.0": Pin(*other[1:]).listed()})

    found = fake.releases([HTTPX, other])

    assert found[HTTPX] is None
    assert found[other]
    assert set(fake.paths) == {"/pypi/h11/0.16.0/json", "/pypi/httpx/0.28.1/json"}


@pytest.mark.parametrize(
    "change",
    [
        {"url": None},
        {"digests": {}},
        {"digests": {"sha256": "short"}},
        {"upload_time_iso_8601": "yesterday"},
        {"upload_time_iso_8601": None},
        {"yanked": None},
    ],
)
def test_a_malformed_file_spoils_the_whole_answer(change: dict[str, Any]) -> None:
    fake = FakePypi({"httpx/0.28.1": PIN.listed(**change)})

    assert fake.releases([HTTPX]) == {HTTPX: None}


def test_names_cannot_leave_their_place_in_the_address() -> None:
    fake = FakePypi()

    fake.releases([PackageVersion(PYTHON, "../../x?y=", "1/../2")])

    assert all(path.startswith("/pypi/") for path in fake.paths)
    assert all(path.endswith("/json") for path in fake.paths)


@pytest.mark.parametrize(
    ("url", "hosted"),
    [
        (URL, True),
        (URL.replace("https", "http"), False),
        (URL.replace("pythonhosted.org", "pythonhosted.org.evil.example"), False),
        (URL.replace("https://", "https://user@"), False),
        ("https://[", False),
        ("", False),
    ],
)
def test_only_pypis_own_file_host_counts(url: str, hosted: bool) -> None:
    assert is_hosted(url) is hosted

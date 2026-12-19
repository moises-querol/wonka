"""What Go's public services answer is untrusted, and a missing answer is no error."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import pairwise

import pytest
from fake_go import COMMITTED, FakeGoServices, Module

from wonka.dependencies import goproxy
from wonka.lockfiles.model import PackageVersion
from wonka.toolchain import GO

TOML = Module("github.com/BurntSushi/toml", "v1.3.2")
TOML_PATH = "github.com/!burnt!sushi/toml"
UUID = Module("example.com/uuid", "v1.2.0")
DAYS = 7


@pytest.fixture
def services() -> FakeGoServices:
    return FakeGoServices()


def only(services: FakeGoServices, module: Module = UUID) -> goproxy.Release | None:
    version = PackageVersion(GO, module.name, module.version)
    return services.releases([version], DAYS)[version]


def ago(days: float) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


def test_a_release_is_its_hashes_and_date(services: FakeGoServices) -> None:
    services.publish(Module(TOML_PATH, TOML.version))
    path = f"sum.golang.org/lookup/{TOML_PATH}@v1.3.2"
    services.answers[path] = f"5\n{TOML.sums}\ntree\n"

    assert only(services, TOML) == goproxy.Release(TOML.hashes, COMMITTED)
    # A capital goes out as the services take it.
    assert f"proxy.golang.org/{TOML_PATH}/@v/v1.3.2.info" in services.paths


def test_a_version_the_services_do_not_have(services: FakeGoServices) -> None:
    assert only(services) == goproxy.Release()


def test_a_version_the_checksum_database_does_not_have(
    services: FakeGoServices,
) -> None:
    services.publish(UUID)
    services.answers["sum.golang.org/lookup/example.com/uuid@v1.2.0"] = 410

    assert only(services) == goproxy.Release()


@pytest.mark.parametrize("days", [0.5, 3.5, 6.5])
def test_a_version_logged_lately_is_not_as_old_as_its_commit_says(
    services: FakeGoServices, days: float
) -> None:
    services.publish(UUID, number=services.number(ago(days)))

    release = only(services)

    assert release is not None
    assert release.released is not None
    # The time is that of the end of the day it was logged in.
    late = release.released - ago(days)
    assert timedelta(0) < late <= timedelta(days=1)


def test_a_commit_in_the_future_stays_one(services: FakeGoServices) -> None:
    future = datetime.now(UTC) + timedelta(days=30)
    services.publish(UUID, future, number=services.number(ago(2)))

    release = only(services)

    assert release is not None
    assert release.released == future


@pytest.mark.parametrize(
    ("line", "retracted"),
    [
        ("retract v1.2.0", True),
        ("retract (\n\t[v1.1.0, v1.3.0] // broken\n)", True),
        ("retract v1.1.0", False),
        ("retract [v1.2.1, v1.3.0]", False),
    ],
)
def test_the_newest_go_mod_says_what_is_taken_back(
    services: FakeGoServices, line: str, retracted: bool
) -> None:
    services.publish(UUID)
    services.publish(Module(UUID.name, "v1.10.0"), mod=f"\n{line}\n")
    services.publish(Module(UUID.name, "v1.11.0-rc.1"), mod="\nretract v1.2.0\n")

    release = only(services)

    assert release is not None
    assert release.retracted is retracted


@pytest.mark.parametrize(
    ("path", "answer"),
    [
        ("proxy.golang.org/example.com/uuid/@v/v1.2.0.info", "{}"),
        ("proxy.golang.org/example.com/uuid/@v/v1.2.0.info", '{"Time": "2020-01-01"}'),
        ("proxy.golang.org/example.com/uuid/@v/v1.2.0.info", 302),
        ("proxy.golang.org/example.com/uuid/@v/list", "<html>"),
        ("proxy.golang.org/example.com/uuid/@v/v1.2.0.mod", "retract [v1.0.0\n"),
        ("proxy.golang.org/example.com/uuid/@v/v1.2.0.mod", "retract one\n"),
        ("sum.golang.org/lookup/example.com/uuid@v1.2.0", "<html>"),
        ("sum.golang.org/lookup/example.com/uuid@v1.2.0", f"5\n{TOML.sums}"),
        ("sum.golang.org/lookup/example.com/uuid@v1.2.0", f"x\n{UUID.sums}"),
        ("sum.golang.org/lookup/example.com/uuid@v1.2.0", 403),
    ],
)
def test_an_answer_that_cannot_be_read_is_unknown(
    services: FakeGoServices,
    path: str,
    answer: str | int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    services.publish(UUID)
    assert path in services.answers
    services.answers[path] = answer

    assert only(services) is None
    assert "evil" not in caplog.text
    assert "html" not in caplog.text


@pytest.mark.parametrize("answer", ["", "[]\n", "{}\n", "<html>", '{"Path": 1}', 403])
def test_without_the_index_no_date_is_known(
    services: FakeGoServices, monkeypatch: pytest.MonkeyPatch, answer: str | int
) -> None:
    services.publish(UUID)
    monkeypatch.setattr(services, "_counted", lambda request, path: answer)

    assert only(services) is None


def test_the_newest_version_that_is_old_enough(services: FakeGoServices) -> None:
    name = UUID.name
    services.publish(Module(name, "v1.9.0"))
    services.publish(Module(name, "v1.10.0"))
    # Its commit claims to be old.
    services.publish(Module(name, "v1.11.0"), number=services.number(ago(2)))
    services.publish(Module(name, "v1.12.0"), ago(1))
    services.publish(Module(name, "v1.13.0-rc.1"))

    assert services.newest(name, DAYS) == "v1.10.0"
    assert services.newest(name, 0) == "v1.12.0"


def test_a_module_with_only_new_versions_gets_its_newest(
    services: FakeGoServices,
) -> None:
    services.publish(Module(UUID.name, "v0.1.0"), ago(3))
    services.publish(Module(UUID.name, "v0.2.0"), ago(2))

    assert services.newest(UUID.name, DAYS) == "v0.2.0"


def test_a_version_taken_back_is_not_chosen(services: FakeGoServices) -> None:
    services.publish(UUID)
    services.publish(Module(UUID.name, "v1.3.0"), mod="\nretract v1.3.0\n")

    assert services.newest(UUID.name, DAYS) == "v1.2.0"


@pytest.mark.parametrize(
    ("mod", "chosen"), [("", "v2.0.0+incompatible"), ("\ngo 1.20\n", "v1.2.0")]
)
def test_an_incompatible_version_counts_only_without_a_go_mod(
    services: FakeGoServices, mod: str, chosen: str
) -> None:
    services.publish(UUID, mod=mod)
    services.publish(Module(UUID.name, "v2.0.0+incompatible"))

    assert services.newest(UUID.name, DAYS) == chosen


def test_a_module_without_versions_gets_its_newest_commit(
    services: FakeGoServices,
) -> None:
    version = "v0.0.0-20200101100000-abcdefabcdef"
    services.publish(Module(UUID.name, version))
    services.answers[f"proxy.golang.org/{UUID.name}/@v/list"] = ""
    services.answers[f"proxy.golang.org/{UUID.name}/@latest"] = (
        f'{{"Version": "{version}"}}'
    )

    assert services.newest(UUID.name, DAYS) == version


def test_a_module_the_proxy_does_not_have(services: FakeGoServices) -> None:
    with pytest.raises(goproxy.GoError, match=r"has no module example\.com/uuid"):
        services.newest(UUID.name, DAYS)


def test_versions_are_ordered_as_go_does() -> None:
    ordered = [
        "v0.0.0-20200101100000-abcdefabcdef",
        "v1.0.0-alpha",
        "v1.0.0-alpha.2",
        "v1.0.0-alpha.10",
        "v1.0.0-alpha.beta",
        "v1.0.0",
        "v1.9.0",
        "v1.10.0",
        "v2.0.0+incompatible",
    ]

    for older, newer in pairwise(ordered):
        assert goproxy.precedence(older) < goproxy.precedence(newer)

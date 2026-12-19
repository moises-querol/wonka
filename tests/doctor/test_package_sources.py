"""The doctor finds a host that cannot ask about packages before an issue needs it."""

from __future__ import annotations

from types import ModuleType

import pytest
from helpers import check_lines, config_file, configure

from wonka import cli
from wonka.dependencies import crates, goproxy, npm, pypi
from wonka.dependencies.osv import OsvError
from wonka.dependencies.web import ApiError
from wonka.doctor import command as doctor
from wonka.lockfiles.model import Package


def _asks(monkeypatch: pytest.MonkeyPatch, error: Exception | None = None) -> list[str]:
    asked: list[str] = []

    def known_reports(packages: list[Package]) -> list[object]:
        asked.extend(package.name for package in packages)
        if error:
            raise error
        return []

    monkeypatch.setattr(doctor, "known_reports", known_reports)
    return asked


@pytest.mark.parametrize("value", ["auto", "ask"])
def test_a_host_that_reaches_osv_passes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    configure(f'[dependencies]\nnew_packages = "{value}"\n')
    asked = _asks(monkeypatch)

    assert cli.main(["doctor"]) == 0

    assert check_lines(capsys.readouterr().out, "OSV") == [
        "[PASS] OSV: https://api.osv.dev answers"
    ]
    assert asked == ["requests"]


def test_a_firewall_fails_the_check_and_names_the_host(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _asks(monkeypatch, OsvError("OSV could not check the packages: no route."))

    assert cli.main(["doctor"]) == 1

    (line,) = check_lines(capsys.readouterr().out, "OSV")
    assert line.startswith("[FAIL] OSV: OSV could not check the packages: no route. ")
    assert "Let this host reach https://api.osv.dev" in line


def test_nothing_is_asked_when_no_package_is_ever_added(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[dependencies]\nnew_packages = "never"\n')
    asked = _asks(monkeypatch)

    assert cli.main(["doctor"]) == 0

    (line,) = check_lines(capsys.readouterr().out, "OSV")
    assert line.startswith("[NOT VERIFIED] OSV: not needed")
    assert asked == []


def test_an_invalid_config_leaves_it_unverified(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_file().write_text("[dependencies]\nnew_packages = 3\n", encoding="utf-8")
    asked = _asks(monkeypatch)

    assert cli.main(["doctor"]) == 1

    (line,) = check_lines(capsys.readouterr().out, "OSV")
    assert line.startswith("[NOT VERIFIED] OSV: the config file is invalid")
    assert asked == []


@pytest.mark.parametrize(
    ("name", "registry", "url"),
    [
        ("PyPI", pypi, "https://pypi.org"),
        ("npm", npm, "https://registry.npmjs.org"),
        ("Go modules", goproxy, "https://proxy.golang.org"),
        ("crates.io", crates, "https://index.crates.io"),
    ],
)
def test_a_host_that_cannot_reach_a_registry_fails(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    registry: ModuleType,
    url: str,
) -> None:
    def unreachable(version: object) -> None:
        raise ApiError(f"{name} could not check the packages: no route.")

    assert cli.main(["doctor"]) == 0
    assert check_lines(capsys.readouterr().out, name) == [
        f"[PASS] {name}: {url} answers"
    ]
    monkeypatch.setattr(registry, "check_reachable", unreachable)

    assert cli.main(["doctor"]) == 1

    (line,) = check_lines(capsys.readouterr().out, name)
    assert line.startswith(f"[FAIL] {name}: {name} could not check the packages: no")
    assert f"Let this host reach {url}" in line


def test_no_registry_is_asked_when_no_package_is_ever_added(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[dependencies]\nnew_packages = "never"\n')
    for registry in (pypi, npm, goproxy, crates):
        monkeypatch.setattr(registry, "check_reachable", lambda version: 1 / 0)

    assert cli.main(["doctor"]) == 0

    out = capsys.readouterr().out
    for name in ("PyPI", "npm", "Go modules", "crates.io"):
        (line,) = check_lines(out, name)
        assert line.startswith(f"[NOT VERIFIED] {name}: not needed")

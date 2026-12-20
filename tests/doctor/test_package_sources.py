"""The doctor finds a host that cannot ask about packages before an issue needs it."""

from __future__ import annotations

import pytest
from helpers import check_lines, config_file, configure

from wonka import cli
from wonka.dependencies.osv import OsvError
from wonka.dependencies.pypi import PypiError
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


def test_a_host_that_cannot_reach_pypi_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unreachable(version: object) -> None:
        raise PypiError("PyPI could not check the packages: no route.")

    assert cli.main(["doctor"]) == 0
    assert check_lines(capsys.readouterr().out, "PyPI") == [
        "[PASS] PyPI: https://pypi.org answers"
    ]
    monkeypatch.setattr(doctor, "check_reachable", unreachable)

    assert cli.main(["doctor"]) == 1

    (line,) = check_lines(capsys.readouterr().out, "PyPI")
    assert line.startswith("[FAIL] PyPI: PyPI could not check the packages: no route.")
    assert "Let this host reach https://pypi.org" in line


def test_pypi_is_not_asked_when_no_package_is_ever_added(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[dependencies]\nnew_packages = "never"\n')
    monkeypatch.setattr(doctor, "check_reachable", lambda version: 1 / 0)

    assert cli.main(["doctor"]) == 0

    (line,) = check_lines(capsys.readouterr().out, "PyPI")
    assert line.startswith("[NOT VERIFIED] PyPI: not needed")

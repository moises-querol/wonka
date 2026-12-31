"""Doctor's check of the proxy `[sandbox] install_proxy` keeps an install to."""

from __future__ import annotations

import subprocess

import pytest
from helpers import PASTA_HELP, PASTA_VERSION, check_lines, configure

from wonka import cli, environment

_PROXY = "http://127.0.0.1:3128"


def _pasta(
    monkeypatch: pytest.MonkeyPatch, help_text: str = PASTA_HELP
) -> list[list[str]]:
    """Answer every call with success, pasta with its version and help text."""
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        if arguments[0] == "pasta":
            printed = help_text if "--help" in arguments else PASTA_VERSION
            return subprocess.CompletedProcess(arguments, 0, printed, "")
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)
    return calls


def test_doctor_reports_the_proxy_and_the_pasta_that_keeps_installs_to_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(f'[sandbox]\ninstall_proxy = "{_PROXY}"\n')
    calls = _pasta(monkeypatch)

    assert cli.main(["doctor"]) == 0

    assert check_lines(capsys.readouterr().out, "sandbox install proxy") == [
        f"[PASS] sandbox install proxy: installs reach only {_PROXY}, "
        f"through pasta {PASTA_VERSION}"
    ]
    assert [arguments[:2] for arguments in calls if arguments[0] == "pasta"] == [
        ["pasta", "--version"],
        ["pasta", "--help"],
    ]


def test_pasta_without_the_options_fails_naming_the_setting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(f'[sandbox]\ninstall_proxy = "{_PROXY}"\n')
    _pasta(monkeypatch, help_text="usage: passe [OPTION]...\n  --no-map-gw\n")

    assert cli.main(["doctor"]) == 1

    (line,) = check_lines(capsys.readouterr().out, "sandbox install proxy")
    assert line.startswith("[FAIL] sandbox install proxy: ")
    assert "--tcp-ports, --udp-ports" in line
    assert "Install a newer passt" in line
    assert "[sandbox] install_proxy" in line


def test_doctor_without_an_install_proxy_setting_checks_none(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _pasta(monkeypatch)

    assert cli.main(["doctor"]) == 0

    assert check_lines(capsys.readouterr().out, "sandbox install proxy") == []
    assert not [arguments for arguments in calls if "pasta" in arguments]

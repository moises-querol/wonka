"""Doctor's check of the OCI runtime `[sandbox] runtime` names."""

from __future__ import annotations

import subprocess

import pytest
from helpers import check_lines, configure

from wonka import cli, environment

_RUNSC = (
    '{"name":"runsc","path":"/usr/local/bin/runsc",'
    '"version":"runsc version release-20261101.0\\nspec: 1.1.0"}'
)


def _podman(
    monkeypatch: pytest.MonkeyPatch, runtime_found: bool = True
) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        if "info" in arguments:
            if runtime_found:
                return subprocess.CompletedProcess(arguments, 0, _RUNSC, "")
            return subprocess.CompletedProcess(
                arguments, 125, "", 'Error: default OCI runtime "runsc" not found'
            )
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)
    return calls


def test_doctor_reports_the_runtime_and_probes_the_image_under_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[sandbox]\nruntime = "runsc"\n')
    calls = _podman(monkeypatch)

    assert cli.main(["doctor"]) == 0

    output = capsys.readouterr().out
    assert check_lines(output, "sandbox runtime") == [
        "[PASS] sandbox runtime: containers run under /usr/local/bin/runsc, "
        "runsc version release-20261101.0"
    ]
    (probe,) = [arguments for arguments in calls if "run" in arguments[1:3]]
    assert probe[:3] == ["podman", "--runtime=runsc", "run"]
    assert check_lines(output, "python sandbox") == [
        "[PASS] python sandbox: runs with --network=none and cannot reach the network"
    ]


def test_a_runtime_podman_cannot_find_fails_naming_the_setting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[sandbox]\nruntime = "runsc"\n')
    _podman(monkeypatch, runtime_found=False)

    assert cli.main(["doctor"]) == 1

    (line,) = check_lines(capsys.readouterr().out, "sandbox runtime")
    assert line.startswith(
        '[FAIL] sandbox runtime: podman cannot use the runtime "runsc"'
    )
    assert "[sandbox] runtime" in line


def test_without_a_runtime_setting_doctor_checks_none(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = _podman(monkeypatch)

    assert cli.main(["doctor"]) == 0

    assert check_lines(capsys.readouterr().out, "sandbox runtime") == []
    assert not any("info" in arguments for arguments in calls)

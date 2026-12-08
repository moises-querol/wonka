from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from helpers import (
    FakePodman,
    check_lines,
    configure,
    container,
)

from wonka import cli, environment
from wonka.doctor import command as doctor
from wonka.doctor.checklist import Checklist


def test_pythons_built_in_image_is_pulled_and_probed_without_an_image_setting(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 0

    image = "ghcr.io/astral-sh/uv:debian"
    assert ["podman", "pull", "--quiet", image] in calls
    (probe,) = [arguments for arguments in calls if arguments[1] == "run"]
    assert "--network=none" in probe
    assert probe[-4:-1] == [image, "python", "-c"]
    output = capsys.readouterr().out
    assert check_lines(output, "sandbox") == [
        "[PASS] sandbox: every repository's code runs in podman"
    ]
    assert check_lines(output, "python sandbox image") == [
        f"[PASS] python sandbox image: {image} can be pulled"
    ]
    assert check_lines(output, "python sandbox") == [
        "[PASS] python sandbox: runs with --network=none and cannot reach the network"
    ]
    assert "on the host" not in output


def test_the_sandbox_image_runs_without_a_network(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 0

    (probe,) = [arguments for arguments in calls if arguments[1] == "run"]
    assert probe[:7] == [
        "podman",
        "run",
        "--rm",
        "--init",
        "--read-only",
        "--userns=keep-id",
        "--network=none",
    ]
    assert probe[-3:-1] == ["python", "-c"]
    assert probe[-4] == "wonka-python"
    output = capsys.readouterr().out
    assert check_lines(output, "python sandbox") == [
        "[PASS] python sandbox: runs with --network=none and cannot reach the network"
    ]
    assert check_lines(output, doctor.LEFTOVER_CONTAINERS) == [
        "[PASS] leftover sandbox containers: none"
    ]


def test_a_sandbox_image_of_a_registry_is_pulled_even_with_a_copy_here(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    image = "ghcr.io/acme/wonka-python:0.1.0"
    configure(f'[toolchains.python]\nimage = "{image}"\n')
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 0

    assert ["podman", "pull", "--quiet", image] in calls
    assert check_lines(capsys.readouterr().out, "python sandbox image") == [
        f"[PASS] python sandbox image: {image} can be pulled"
    ]


def test_a_sandbox_image_its_registry_refuses_fails_though_a_copy_still_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[toolchains.python]\nimage = "ghcr.io/acme/wonka-python:0.1.0"\n')

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if arguments[1] == "pull":
            return subprocess.CompletedProcess(arguments, 125, "", "unauthorized")
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 1

    output = capsys.readouterr().out
    assert check_lines(output, "python sandbox image") == [
        "[FAIL] python sandbox image: podman could not pull "
        "ghcr.io/acme/wonka-python:0.1.0: unauthorized. Install podman, check "
        "[toolchains.python] image, and make its package public or run `podman "
        "login` for its registry."
    ]
    assert check_lines(output, "python sandbox")[0].startswith("[PASS] python sandbox:")


@pytest.mark.parametrize("image", ["localhost/wonka-python", "wonka-python"])
def test_a_sandbox_image_with_no_registry_is_not_pulled(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], image: str
) -> None:
    configure(f'[toolchains.python]\nimage = "{image}"\n')
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 0

    assert not [arguments for arguments in calls if arguments[1] == "pull"]
    assert check_lines(capsys.readouterr().out, "python sandbox image") == [
        f"[PASS] python sandbox image: {image} names no registry, so only this machine "
        "can use it"
    ]


def test_a_leftover_container_fails_and_names_wonka_clean(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    monkeypatch.setattr(doctor.sandbox, "probe", lambda image: "runs, offline")
    fake_podman.containers = [container("abc", "acme/widgets/42")]

    assert cli.main(["doctor"]) == 1

    output = capsys.readouterr().out
    assert check_lines(output, doctor.LEFTOVER_CONTAINERS) == [
        "[FAIL] leftover sandbox containers: left behind by a killed run or a "
        "reboot: abc (exited) of acme/widgets/42. Remove them with `wonka clean`."
    ]


def test_a_container_whose_issue_is_running_is_no_leftover(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    monkeypatch.setattr(doctor.sandbox, "probe", lambda image: "runs, offline")
    monkeypatch.setattr(doctor.sandbox, "issue_in_use", lambda identity: True)
    fake_podman.containers = [container("abc", "acme/widgets/42")]

    cli.main(["doctor"])

    assert check_lines(capsys.readouterr().out, doctor.LEFTOVER_CONTAINERS) == [
        "[PASS] leftover sandbox containers: none"
    ]


def test_a_failed_podman_listing_fails_instead_of_finding_none(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    monkeypatch.setattr(doctor.sandbox, "probe", lambda image: "runs, offline")
    fake_podman.listing_fails = True

    assert cli.main(["doctor"]) == 1

    assert check_lines(capsys.readouterr().out, doctor.LEFTOVER_CONTAINERS) == [
        "[FAIL] leftover sandbox containers: podman ps failed: . Check that "
        "podman is installed and `podman ps` works."
    ]


def test_an_unlabelled_container_of_the_image_is_named_but_passes(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    monkeypatch.setattr(doctor.sandbox, "probe", lambda image: "runs, offline")
    fake_podman.containers = [
        container("abc", image="localhost/wonka-python:latest"),
        container("def"),
    ]

    cli.main(["doctor"])

    assert check_lines(capsys.readouterr().out, doctor.LEFTOVER_CONTAINERS) == [
        "[PASS] leftover sandbox containers: none; of wonka-python without "
        "Wonka's label: abc (exited)"
    ]
    assert fake_podman.removed == []


def test_doctor_without_podman_fails_the_sandbox_check_naming_podman_and_passt(
    fake_podman: FakePodman,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)

    assert cli.main(["doctor"]) == 1

    assert fake_podman.calls == []
    output = capsys.readouterr().out
    assert check_lines(output, "sandbox") == [
        "[FAIL] sandbox: podman is not installed, and every repository's code "
        "runs in a Podman container. Install podman and passt."
    ]
    assert not check_lines(output, "python sandbox")
    assert not check_lines(output, doctor.LEFTOVER_CONTAINERS)


@pytest.mark.parametrize(
    ("returncode", "stdout", "stderr", "failure"),
    [
        (125, "", "Error: wonka-python: image not known", "image not known"),
        (1, "ran\n", "", "reached the network"),
    ],
)
def test_a_broken_sandbox_image_is_actionable(
    returncode: int,
    stdout: str,
    stderr: str,
    failure: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    monkeypatch.setattr(
        environment.subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(
            arguments, returncode, stdout, stderr
        ),
    )

    assert cli.main(["doctor"]) == 1

    output = capsys.readouterr().out
    assert check_lines(output, "python sandbox")[0].startswith(
        "[FAIL] python sandbox: "
    )
    assert failure in output
    assert "confirm it stays offline" in output


def test_a_missing_podman_fails_the_sandbox_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')

    def missing(arguments: list[str], **kwargs: object) -> None:
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr(environment.subprocess, "run", missing)

    assert cli.main(["doctor"]) == 1

    output = capsys.readouterr().out
    assert check_lines(output, "python sandbox")[0].startswith(
        "[FAIL] python sandbox: podman is required"
    )
    assert "Install podman" in output


def test_only_pythons_image_is_pulled_and_probed(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(
        '[toolchains.python]\nimage = "wonka-python"\n'
        '[toolchains.node]\nimage = "registry.example.com/node:26"\n'
    )
    probed: list[str] = []
    monkeypatch.setattr(doctor.sandbox, "pull", lambda image: f"{image} pulled")
    monkeypatch.setattr(
        doctor.sandbox, "probe", lambda image: probed.append(image) or "offline"
    )

    cli.main(["doctor"])

    output = capsys.readouterr().out
    assert "[PASS] python sandbox image: wonka-python pulled" in output
    assert "node sandbox" not in output
    assert probed == ["wonka-python"]


def test_pythons_image_takes_its_default_version(
    monkeypatch: pytest.MonkeyPatch,
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure(
        '[toolchains.python]\nimage = "registry.example.com/uv:{version}"\n'
        'default_version = "trixie"\n'
    )
    probed: list[str] = []
    monkeypatch.setattr(doctor.sandbox, "pull", lambda image: f"{image} pulled")
    monkeypatch.setattr(
        doctor.sandbox, "probe", lambda image: probed.append(image) or "offline"
    )

    cli.main(["doctor"])

    assert probed == ["registry.example.com/uv:trixie"]


def test_a_python_image_with_no_version_to_fill_fails_naming_the_table(
    fake_podman: FakePodman, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[toolchains.python]\nimage = "registry.example.com/uv:{version}"\n')

    assert cli.main(["doctor"]) == 1

    (line,) = check_lines(capsys.readouterr().out, "python sandbox image")
    assert line.startswith("[FAIL] python sandbox image: [toolchains.python] image")
    assert "default_version" in line


def test_doctor_in_a_container_checks_the_sandbox_through_container_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    marker = tmp_path / ".containerenv"
    marker.touch()
    monkeypatch.setattr(doctor, "CONTAINER_MARKERS", (marker,))
    socket = "unix:///run/user/1000/podman/podman.sock"
    monkeypatch.setenv("CONTAINER_HOST", socket)
    calls: list[list[str]] = []
    sockets: list[str | None] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        sockets.append(doctor.os.environ.get("CONTAINER_HOST"))
        listing = arguments[1:3] == ["ps", "-a"]
        return subprocess.CompletedProcess(
            arguments, 0, "[]" if listing else "ran\n", ""
        )

    monkeypatch.setattr(environment.subprocess, "run", run)

    assert cli.main(["doctor"]) == 0

    output = capsys.readouterr().out
    assert check_lines(output, "sandbox") == [
        f"[PASS] sandbox: every repository's code runs in podman through "
        f"CONTAINER_HOST {socket}"
    ]
    assert check_lines(output, "python sandbox")[0].startswith("[PASS]")
    assert check_lines(output, doctor.LEFTOVER_CONTAINERS)[0].startswith("[PASS]")
    assert [arguments[1] for arguments in calls] == ["pull", "run", "ps"]
    assert sockets == [socket] * 3


@pytest.mark.parametrize("marker", [".containerenv", ".dockerenv"])
def test_doctor_in_a_container_without_container_host_fails_naming_it(
    marker: str,
    tmp_path: Path,
    fake_podman: FakePodman,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / marker).touch()
    monkeypatch.setattr(
        doctor,
        "CONTAINER_MARKERS",
        (tmp_path / ".containerenv", tmp_path / ".dockerenv"),
    )

    assert cli.main(["doctor"]) == 1

    assert fake_podman.calls == []
    output = capsys.readouterr().out
    assert check_lines(output, "sandbox") == [
        "[FAIL] sandbox: Wonka runs in a container and CONTAINER_HOST is not "
        "set, so podman cannot start a sandbox next to it. Mount the host "
        "user's Podman socket and set CONTAINER_HOST to it."
    ]
    assert not check_lines(output, "python sandbox")
    assert not check_lines(output, doctor.LEFTOVER_CONTAINERS)


def test_offline_checks_pull_nothing_ask_github_nothing_and_print_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[list[str]] = []

    def run(arguments: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, "[]", "")

    def no_identity() -> None:
        raise AssertionError("offline checks asked GitHub who is signed in")

    monkeypatch.setattr(environment.subprocess, "run", run)
    monkeypatch.setattr(doctor.settings, "github_account", no_identity)
    checklist = Checklist(echo=False)

    doctor.offline_checks(checklist, "")

    names = [result.name for result in checklist.results]
    assert names[:5] == [
        ".env",
        "config file",
        "git installation",
        "gh installation",
        "uv installation",
    ]
    assert {"workspace", "sandbox", "leftover sandbox containers"} <= set(names)
    assert "GitHub identity" not in names
    assert not any("sandbox image" in name for name in names)
    assert [arguments[1:3] for arguments in calls] == [["ps", "-a"]]
    assert not checklist.failed
    assert capsys.readouterr().out == ""

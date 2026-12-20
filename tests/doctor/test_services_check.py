"""The doctor's check of the systemd units that keep Wonka running."""

from __future__ import annotations

import pytest
from fake_systemd import FakeSystemd
from helpers import check_lines

from wonka import cli, services
from wonka.doctor import command as doctor
from wonka.git import GitError

NAME = "background services"


@pytest.fixture
def systemd(local_tools: None, monkeypatch: pytest.MonkeyPatch) -> FakeSystemd:
    fake = FakeSystemd(doctor.process.run)
    monkeypatch.setattr(doctor.process, "run", fake.run)
    return fake


def checked(capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    assert cli.main(["doctor"]) == 0
    (line,) = check_lines(capsys.readouterr().out, NAME)
    return line


def test_no_units_pass_and_name_setup(
    systemd: FakeSystemd, capsys: pytest.CaptureFixture[str]
) -> None:
    assert checked(capsys) == (
        f"[PASS] {NAME}: none; `wonka setup` can install the systemd units"
    )


def test_a_crontab_that_runs_work_passes(
    systemd: FakeSystemd, capsys: pytest.CaptureFixture[str]
) -> None:
    systemd.crontab = "*/5 * * * * wonka work\n"

    assert checked(capsys) == f"[PASS] {NAME}: your crontab runs `wonka work`"


def test_running_units_pass_by_name(
    systemd: FakeSystemd, capsys: pytest.CaptureFixture[str]
) -> None:
    services.install(services.WORK_UNITS)

    assert checked(capsys) == (
        f"[PASS] {NAME}: systemd runs wonka-work.timer, wonka-clean.timer"
    )


@pytest.mark.parametrize(
    ("case", "problem"),
    [
        ("stopped", "wonka-work.timer not enabled and active"),
        ("outdated", "wonka-work.service missing or not as this version ships"),
        ("no linger", "they stop when you log out"),
        ("cron too", "your crontab runs `wonka work` too"),
    ],
)
def test_each_problem_of_installed_units_warns(
    case: str,
    problem: str,
    systemd: FakeSystemd,
    capsys: pytest.CaptureFixture[str],
) -> None:
    services.install(services.WORK_UNITS)
    if case == "stopped":
        systemd.active.remove(services.WORK_TIMER)
    elif case == "outdated":
        (services.unit_folder() / "wonka-work.service").unlink()
    elif case == "no linger":
        systemd.linger = False
    else:
        systemd.crontab = "*/5 * * * * wonka work\n"

    line = checked(capsys)

    assert line.startswith(f"[WARN] {NAME}: {problem}")


def test_a_systemd_that_does_not_answer_is_not_verified(
    systemd: FakeSystemd, capsys: pytest.CaptureFixture[str]
) -> None:
    services.install(services.WORK_UNITS)
    systemd.error = GitError("systemctl failed: Failed to connect to bus")

    assert checked(capsys).startswith(f"[NOT VERIFIED] {NAME}: ")

"""Setup's last step: the systemd units that keep Wonka running."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from answers import lines, scripted
from fake_github import FakeGH
from fake_systemd import FakeSystemd, install_wonka

from wonka import cli, services
from wonka.config_file import load_config
from wonka.git import GitError, process

QUESTION = "What systemd keeps running"
DEPLOY = Path(__file__).parents[2] / "deploy"
WORK_FILES = {
    "wonka-work.service",
    "wonka-work.timer",
    "wonka-clean.service",
    "wonka-clean.timer",
}


@pytest.fixture
def systemd(
    fake_gh: FakeGH, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> FakeSystemd:
    """A host with Wonka installed, a systemd user instance, and no units."""
    fake = FakeSystemd(fake_gh.run)
    monkeypatch.setattr(process, "run", fake.run)
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")
    install_wonka(tmp_path / "home")
    return fake


def written() -> set[str]:
    folder = services.unit_folder()
    return {path.name for path in folder.iterdir()} if folder.is_dir() else set()


def run_setup(
    monkeypatch: pytest.MonkeyPatch, choice: str, repositories: str = "acme/widgets"
) -> list[str]:
    """Run setup with `choice` at its last step; return the questions it asked."""
    questions = scripted(
        monkeypatch,
        ["", "ollama", "", "", "", repositories, choice, "yes", "no"],
    )
    assert cli.main(["setup"]) == 0
    return questions


def test_work_installs_and_starts_the_timers_on_the_chosen_repositories(
    systemd: FakeSystemd, monkeypatch: pytest.MonkeyPatch, home_config: Path
) -> None:
    run_setup(monkeypatch, "work")

    assert written() == WORK_FILES
    for name in WORK_FILES:
        installed = services.unit_folder() / name
        assert installed.read_text() == (DEPLOY / name).read_text()
    assert systemd.enabled == systemd.active == set(services.WORK_UNITS)
    loaded = load_config(home_config, required=True)
    assert loaded.github.repositories == ("acme/widgets",)


def test_skip_is_the_default_and_changes_nothing(
    systemd: FakeSystemd, monkeypatch: pytest.MonkeyPatch, home_config: Path
) -> None:
    questions = run_setup(monkeypatch, "")

    assert f"{QUESTION} [skip]: " in questions
    assert written() == set()
    assert systemd.enabled == set()
    assert load_config(home_config, required=True).github.repositories == ()


def test_refusing_the_review_starts_nothing(
    systemd: FakeSystemd, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripted(
        monkeypatch, ["", "ollama", "", "", "", "acme/widgets", "work", "no", "no"]
    )

    cli.main(["setup"])

    assert written() == set()
    assert systemd.enabled == set()


def test_serve_is_offered_only_with_its_secret_in_the_home_env(
    systemd: FakeSystemd,
    monkeypatch: pytest.MonkeyPatch,
    home_env: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The unit does not see the variables of the shell setup runs in.
    monkeypatch.setenv("WONKA_WEBHOOK_SECRET", "from-the-shell")
    run_setup(monkeypatch, "")
    assert "1 skip, 2 work\n" in capsys.readouterr().out

    home_env.write_text("WONKA_WEBHOOK_SECRET=secret\n", encoding="utf-8")
    run_setup(monkeypatch, "serve")

    assert written() == {*WORK_FILES, "wonka-serve.service"}
    assert systemd.active == set(services.SERVE_UNITS)


def test_setup_again_keeps_the_choice_and_leaves_running_units_alone(
    systemd: FakeSystemd,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_setup(monkeypatch, "work")
    systemd.restarted.clear()
    capsys.readouterr()

    questions = scripted(monkeypatch, ["", "", "", "", "", "", "", "no"])
    assert cli.main(["setup"]) == 0

    assert f"{QUESTION} [work]: " in questions
    assert "Nothing to change" in capsys.readouterr().out
    assert systemd.restarted == []


def test_setup_again_replaces_an_outdated_unit_and_restarts_only_it(
    systemd: FakeSystemd, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_setup(monkeypatch, "work")
    systemd.restarted.clear()
    timer = services.unit_folder() / services.WORK_TIMER
    timer.write_text("[Timer]\nOnCalendar=hourly\n")

    scripted(monkeypatch, ["", "", "", "", "", "", "", "yes", "no"])
    assert cli.main(["setup"]) == 0

    assert lines(timer) == lines(DEPLOY / services.WORK_TIMER)
    assert systemd.restarted == [services.WORK_TIMER]


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("cron", "Your crontab already runs `wonka work`"),
        ("no systemd", "this host has no systemd"),
        ("no session", "export XDG_RUNTIME_DIR"),
        ("not installed", "run the installer first"),
        ("no repositories", "no repositories to take issues from yet"),
    ],
)
def test_setup_says_why_it_does_not_ask(
    case: str,
    reason: str,
    systemd: FakeSystemd,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if case == "cron":
        systemd.crontab = "*/5 * * * * cd ~/wonka && uv run wonka work >> log\n"
    elif case == "no systemd":
        monkeypatch.setattr(shutil, "which", lambda name: None)
    elif case == "no session":
        systemd.error = GitError("systemctl failed: Failed to connect to bus")
    elif case == "not installed":
        (tmp_path / "home" / ".local" / "bin" / "wonka").unlink()
    repositories = "" if case == "no repositories" else "acme/widgets"
    questions = scripted(
        monkeypatch, ["", "ollama", "", "", "", repositories, "yes", "no"]
    )

    cli.main(["setup"])

    assert reason in capsys.readouterr().out
    assert not any(question.startswith(QUESTION) for question in questions)
    assert written() == set()


def test_a_commented_cron_line_does_not_count(systemd: FakeSystemd) -> None:
    systemd.crontab = "# */5 * * * * wonka work\n0 3 * * * wonka clean\n"

    assert not services.cron_runs_work()


def test_a_unit_that_does_not_start_is_reported_and_setup_goes_on(
    systemd: FakeSystemd,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def failing(arguments: list[str], **kwargs: object) -> str:
        if "restart" in arguments:
            raise GitError("systemctl failed: Job failed")
        return systemd.run(arguments, **kwargs)

    monkeypatch.setattr(process, "run", failing)

    run_setup(monkeypatch, "work")

    output = capsys.readouterr().out
    assert "Could not start the systemd units: systemctl failed: Job failed" in output
    assert "[WARN] background services: " in output

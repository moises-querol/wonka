"""The systemd user units in `deploy/` run the installed `wonka` as they should."""

from __future__ import annotations

import configparser
from pathlib import Path

import pytest

DEPLOY = Path(__file__).parents[2] / "deploy"
WONKA = "%h/.local/bin/wonka"


def unit(name: str) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    assert parser.read(DEPLOY / name) == [str(DEPLOY / name)]
    return parser


def test_serve_runs_wonka_serve_and_restarts_on_failure() -> None:
    serve = unit("wonka-serve.service")
    assert serve["Service"]["ExecStart"] == f"{WONKA} serve"
    assert serve["Service"]["Restart"] == "on-failure"
    # A stop signals serve alone, so its running steps can finish.
    assert serve["Service"]["KillMode"] == "mixed"
    assert serve["Install"]["WantedBy"] == "default.target"


def test_work_runs_wonka_work_once() -> None:
    work = unit("wonka-work.service")
    assert work["Service"]["ExecStart"] == f"{WONKA} work"
    assert work["Service"]["Type"] == "oneshot"
    assert "Restart" not in work["Service"]


def test_the_timer_starts_work_every_ten_minutes() -> None:
    timer = unit("wonka-work.timer")
    assert timer["Timer"]["OnCalendar"] == "*:0/10"
    assert timer["Install"]["WantedBy"] == "timers.target"


def test_clean_runs_wonka_clean_once() -> None:
    clean = unit("wonka-clean.service")
    assert clean["Service"]["ExecStart"] == f"{WONKA} clean"
    assert clean["Service"]["Type"] == "oneshot"
    assert "Restart" not in clean["Service"]


def test_the_clean_timer_starts_clean_daily_and_catches_up() -> None:
    timer = unit("wonka-clean.timer")
    assert timer["Timer"]["OnCalendar"] == "daily"
    assert timer["Timer"]["Persistent"] == "true"
    assert timer["Install"]["WantedBy"] == "timers.target"


@pytest.mark.parametrize(
    "name", ["wonka-serve.service", "wonka-work.service", "wonka-clean.service"]
)
def test_services_run_from_home_with_wonka_defaults(name: str) -> None:
    service = unit(name)["Service"]
    assert service["WorkingDirectory"] == "%h"
    for key in ("Environment", "EnvironmentFile"):
        assert key not in service
    text = (DEPLOY / name).read_text()
    for path in (".wonka", "config", ".env", "workspace"):
        assert path not in text

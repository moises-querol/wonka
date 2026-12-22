"""The systemd user units that keep Wonka running: installing and checking them.

`deploy/` holds them, and the wheel ships them. They run `~/.local/bin/wonka`
from the user's home and read `~/.wonka`, so they serve only an installed
Wonka with its default config file.
"""

from __future__ import annotations

import getpass
import re
import shutil
from pathlib import Path

from wonka import settings
from wonka.git import GitError, process
from wonka.setup.files import example

SERVE = "wonka-serve.service"
WORK_TIMER = "wonka-work.timer"
CLEAN_TIMER = "wonka-clean.timer"
# The units systemd starts by itself; a timer starts the service of its name.
WORK_UNITS = (WORK_TIMER, CLEAN_TIMER)
SERVE_UNITS = (*WORK_UNITS, SERVE)

_SYSTEMCTL = ("systemctl", "--user")
_QUERY_SECONDS = 10
# A restart waits for serve's running steps, up to systemd's own 90 seconds.
_START_SECONDS = 120
_CRON_WORK = re.compile(r"^\s*[^#\s].*\bwonka work\b", re.MULTILINE)


def unit_folder() -> Path:
    return Path("~/.config/systemd/user").expanduser()


def _files(units: tuple[str, ...]) -> list[str]:
    """Every file `units` need: themselves, and the service of each timer."""
    services = [unit.replace(".timer", ".service") for unit in units]
    return sorted({*units, *services})


def _is_current(name: str) -> bool:
    """Whether the installed file `name` is the one this version ships."""
    path = unit_folder() / name
    return path.is_file() and path.read_text(encoding="utf-8") == example(
        f"deploy/{name}"
    )


def _running(units: tuple[str, ...]) -> set[str]:
    """Those of `units` systemd has active now and starts again at boot.

    One `systemctl show` answers for all of them: a block of properties for
    each unit, in the order given, separated by blank lines.
    """
    if not units:
        return set()
    shown = process.run(
        [*_SYSTEMCTL, "show", "--property=ActiveState,UnitFileState", *units],
        timeout=_QUERY_SECONDS,
    )
    blocks = shown.strip().split("\n\n")
    return {
        unit
        for unit, block in zip(units, blocks, strict=False)
        if {"ActiveState=active", "UnitFileState=enabled"} <= set(block.split())
    }


def installed() -> tuple[str, ...]:
    """The units systemd starts by itself that this user has a file for."""
    return tuple(unit for unit in SERVE_UNITS if (unit_folder() / unit).is_file())


def cron_runs_work() -> bool:
    """Whether this user's crontab runs `wonka work`."""
    try:
        table = process.run(["crontab", "-l"], timeout=_QUERY_SECONDS)
    except GitError:  # no crontab, or no cron on this host
        return False
    return _CRON_WORK.search(table) is not None


def obstacle() -> str | None:
    """Say why the units cannot run Wonka here, or None when they can."""
    command = Path("~/.local/bin/wonka").expanduser()
    if not command.exists():
        return f"they run {command}, which does not exist; run the installer first"
    default = Path("~/.wonka/config.toml").expanduser()
    if settings.config_path().resolve() != default.resolve():
        return f"they read {default}, but WONKA_CONFIG names another file"
    if shutil.which(_SYSTEMCTL[0]) is None:
        return "this host has no systemd; run `wonka work` from cron instead"
    try:
        process.run([*_SYSTEMCTL, "show-environment"], timeout=_QUERY_SECONDS)
    except GitError as error:
        return (
            f"systemd does not answer for this user ({error}); in a shell opened "
            "with sudo, run: export XDG_RUNTIME_DIR=/run/user/$(id -u)"
        )
    return None


def pending(units: tuple[str, ...]) -> list[str]:
    """The files of `units` that `install` would write, and units it would start."""
    stopped = set(units) - _running(units)
    return [name for name in _files(units) if not _is_current(name) or name in stopped]


def install(units: tuple[str, ...]) -> None:
    """Write the files of `units`, enable them, and start what changed.

    A running unit whose file is already current is left alone.
    """
    changed = pending(units)
    folder = unit_folder()
    folder.mkdir(parents=True, exist_ok=True)
    for name in changed:
        (folder / name).write_text(example(f"deploy/{name}"), encoding="utf-8")
    process.run([*_SYSTEMCTL, "daemon-reload"], timeout=_START_SECONDS)
    process.run([*_SYSTEMCTL, "enable", *units], timeout=_START_SECONDS)
    if started := [unit for unit in units if unit in changed]:
        process.run([*_SYSTEMCTL, "restart", *started], timeout=_START_SECONDS)


def _lingers() -> bool:
    """Whether the user's units run without a login session."""
    shown = process.run(
        ["loginctl", "show-user", getpass.getuser(), "--property=Linger"],
        timeout=_QUERY_SECONDS,
    )
    return "Linger=no" not in shown


def problems(units: tuple[str, ...]) -> list[str]:
    """What keeps the installed `units` from running Wonka as they should."""
    found = []
    running = _running(units)
    if stopped := [unit for unit in units if unit not in running]:
        found.append(
            f"{', '.join(stopped)} not enabled and active; see "
            f"`systemctl --user status {' '.join(stopped)}`"
        )
    if outdated := [name for name in _files(units) if not _is_current(name)]:
        found.append(
            f"{', '.join(outdated)} missing or not as this version ships; "
            "`wonka setup` writes them again, and `systemctl --user edit` keeps "
            "your own changes apart"
        )
    if not _lingers():
        found.append(
            "they stop when you log out; run "
            f"`sudo loginctl enable-linger {getpass.getuser()}`"
        )
    if WORK_TIMER in units and cron_runs_work():
        found.append("your crontab runs `wonka work` too; remove one of the two")
    return found

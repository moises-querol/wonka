"""A fake of `systemctl --user`, `loginctl`, and `crontab` for one user."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from wonka.git import GitError


class FakeSystemd:
    """Answers the commands of `wonka.services`, passing any other to `fallback`.

    `enabled` and `active` hold unit names, `restarted` each restart in order,
    `crontab` the user's table, and `error` fails every `systemctl` command.
    """

    def __init__(self, fallback: Callable[..., str]) -> None:
        self.fallback = fallback
        self.enabled: set[str] = set()
        self.active: set[str] = set()
        self.restarted: list[str] = []
        self.linger = True
        self.crontab = ""
        self.error: GitError | None = None

    def run(self, arguments: list[str], **kwargs: object) -> str:
        if arguments[0] == "loginctl":
            return f"Linger={'yes' if self.linger else 'no'}\n"
        if arguments == ["crontab", "-l"]:
            if not self.crontab:
                raise GitError("crontab failed: no crontab for user")
            return self.crontab
        if arguments[:2] != ["systemctl", "--user"]:
            return self.fallback(arguments, **kwargs)
        if self.error is not None:
            raise self.error
        action, *units = arguments[2:]
        if action == "show":
            return "\n".join(
                f"ActiveState={'active' if unit in self.active else 'inactive'}\n"
                f"UnitFileState={'enabled' if unit in self.enabled else ''}\n"
                for unit in units[1:]  # after --property=...
            )
        if action == "enable":
            self.enabled.update(units)
        elif action == "restart":
            self.restarted += units
            self.active.update(units)
        elif action not in ("daemon-reload", "show-environment"):
            raise AssertionError(f"unexpected command: {arguments}")
        return ""


def install_wonka(home: Path) -> None:
    """Put a `wonka` command where the units expect the installed one."""
    command = home / ".local" / "bin" / "wonka"
    command.parent.mkdir(parents=True)
    command.touch()

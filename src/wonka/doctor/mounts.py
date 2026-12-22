"""Which mount of a container holds a path, read from `/proc/self/mountinfo`.

A container's own files live in its root file system and in the memory file
systems it gets, and are deleted with it; only a mount from the host outlives
it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

# The kernel's table of this process's mounts, one per line.
MOUNTINFO = Path("/proc/self/mountinfo")
# The fields before the mount point, and the one after `-` that names the
# file system's type; see proc_pid_mountinfo(5).
_MOUNT_POINT = 4
_SEPARATOR = "-"
# File systems a container gets of its own, which no host file backs.
EPHEMERAL = frozenset(
    {"tmpfs", "ramfs", "overlay", "proc", "sysfs", "devtmpfs", "devpts", "mqueue"}
)
# The kernel writes a space, tab, newline or backslash in a path as `\` and
# three octal digits.
_ESCAPE = re.compile(r"\\([0-7]{3})")
ROOT = PurePosixPath("/")


@dataclass(frozen=True)
class Mount:
    point: PurePosixPath
    kind: str

    @property
    def from_host(self) -> bool:
        """Whether a host file backs it: not the root, nor a memory one."""
        return self.point != ROOT and self.kind not in EPHEMERAL


def mounts(text: str) -> list[Mount]:
    """The mounts that the lines of a mountinfo file list."""
    found = []
    for line in text.splitlines():
        fields = line.split()
        if _SEPARATOR not in fields:
            continue
        kind = fields[fields.index(_SEPARATOR) + 1]
        point = _ESCAPE.sub(lambda m: chr(int(m.group(1), 8)), fields[_MOUNT_POINT])
        found.append(Mount(PurePosixPath(point), kind))
    return found


def covering(path: Path, listed: list[Mount]) -> Mount | None:
    """The mount that holds `path`: the last listed of the deepest that do."""
    target = PurePosixPath(path.resolve())
    holding = [m for m in listed if m.point == target or m.point in target.parents]
    if not holding:
        return None
    deepest = max(len(m.point.parts) for m in holding)
    return [m for m in holding if len(m.point.parts) == deepest][-1]

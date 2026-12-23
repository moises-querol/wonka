"""Paths below a root that no link can redirect, for host reads and mounts.

A clone and the caches beside it hold what the repository's code wrote, so a
link in any of their folders could point Wonka at a file of the host. A path
is opened one name at a time, relative to the folder opened before it and
without following a link, so a link swapped in meanwhile is refused as well.
The root itself is Wonka's, and may sit below a linked folder of the host.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path, PurePath

_ROOT_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
_FOLDER_FLAGS = _ROOT_FLAGS | os.O_NOFOLLOW
# Non-blocking, so a FIFO the repository put there cannot hang the open.
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class UnsafePathError(ValueError):
    """A path leaves its root, or passes through a link or a file."""


def _names(root: Path, path: PurePath) -> tuple[str, ...]:
    """Return the names leading from root to path, which must stay below it."""
    try:
        relative = path.relative_to(root) if path.is_absolute() else path
    except ValueError as error:
        raise UnsafePathError(f"{path} is not inside {root}") from error
    if ".." in relative.parts or relative.is_absolute():
        raise UnsafePathError(f"{path} is not inside {root}")
    return relative.parts


def _open_folder(root: Path, names: tuple[str, ...]) -> int:
    """Open the folder below root that names lead to, through no link."""
    descriptor = os.open(root, _ROOT_FLAGS)
    try:
        for name in names:
            folder = os.open(name, _FOLDER_FLAGS, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = folder
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def read_bytes(
    root: Path, path: str | PurePath, *, limit: int | None = None
) -> bytes | None:
    """Return a regular file's bytes below root, or None.

    None when the file is missing, is not a regular file, or any folder on the
    way to it, or the file itself, is a link, even one that stays inside root.
    None too when the file holds more than `limit` bytes; the rest stays unread.
    """
    *folders, name = _names(root, PurePath(path))
    try:
        folder = _open_folder(root, tuple(folders))
        try:
            descriptor = os.open(name, _FILE_FLAGS, dir_fd=folder)
        finally:
            os.close(folder)
    except OSError:
        return None
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        return None
    with os.fdopen(descriptor, "rb") as file:
        if limit is None:
            return file.read()
        data = file.read(limit + 1)
    return data if len(data) <= limit else None


def read_text(
    root: Path, path: str | PurePath, *, limit: int | None = None
) -> str | None:
    """Return a regular file's text below root, or None, as `read_bytes`."""
    data = read_bytes(root, path, limit=limit)
    return None if data is None else data.decode("utf-8", errors="replace")


def folder_names(root: Path, path: str | PurePath) -> list[str]:
    """Return the sorted names in a folder below root, reached through no link.

    The list is empty when the folder is missing or is reached through a link.
    """
    try:
        descriptor = _open_folder(root, _names(root, PurePath(path)))
    except OSError:
        return []
    try:
        # A descriptor, which pathlib cannot list.
        return sorted(os.listdir(descriptor))  # noqa: PTH208
    finally:
        os.close(descriptor)


def check_folder(root: Path, path: Path) -> None:
    """Raise UnsafePathError unless no folder from root down to path is a link.

    A missing folder ends the check, since nothing then redirects the path;
    whoever uses it next, such as podman for a mount, refuses it.
    """
    names = _names(root, path)
    descriptor = os.open(root, _ROOT_FLAGS)
    try:
        for index, name in enumerate(names):
            try:
                folder = os.open(name, _FOLDER_FLAGS, dir_fd=descriptor)
            except FileNotFoundError:
                return
            except OSError as error:
                where = root.joinpath(*names[: index + 1])
                raise UnsafePathError(f"{where} is a link or not a folder") from error
            os.close(descriptor)
            descriptor = folder
    finally:
        os.close(descriptor)

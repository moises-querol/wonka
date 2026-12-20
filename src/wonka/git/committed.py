"""Reading one file of a commit, without the working tree or any link."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

# The git modes of a regular file, as opposed to a link, folder, or submodule.
_REGULAR_MODES = ("100644", "100755")
Git = Callable[..., str]


@dataclass(frozen=True)
class CommittedFile:
    """A file of a commit: its git hash, mode, size, and text when it was read."""

    name: str
    blob: str
    mode: str
    size: int
    text: str | None


def read_file(
    git: Git, commit: str, name: str, limit: int | None = None
) -> CommittedFile | None:
    """Return a file of a commit by its path from the root, or None without one.

    Its text is read only from a regular file of at most `limit` bytes, so a
    link, a folder, or a large file is never read.
    """
    listed = git("ls-tree", "-z", commit, "--", name).rstrip("\0")
    if not listed:
        return None
    mode, kind, blob = listed.partition("\t")[0].split()
    size = int(git("cat-file", "-s", blob)) if kind == "blob" else 0
    regular = mode in _REGULAR_MODES and (limit is None or size <= limit)
    text = git("cat-file", "blob", blob) if regular else None
    return CommittedFile(name, blob, mode, size, text)


def read_text(git: Git, commit: str, name: str) -> str | None:
    """Return the text of a regular file of a commit, or None without one."""
    file = read_file(git, commit, name)
    return file.text if file else None

"""Submodules and git repositories inside a clone, which Wonka never publishes.

Wonka does not check out submodules, and git stages a repository inside the
clone as a bare pointer, without its files. Neither shows in `git status` as
work that is lost, so the clone is checked for both, at the same points as for
protected paths.

What code run in the clone wrote may include a repository whose configuration
starts programs, such as `core.fsmonitor`. So git never runs inside a folder
of the clone, unless its repository is one git itself made under the clone's
`.git`, which that code cannot write.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterable, Mapping
from functools import partial
from pathlib import Path, PurePath, PurePosixPath

from wonka import confined
from wonka.git.protected import Git

# Keeps `git status` and `git diff` from running git inside a submodule. Unlike
# the `diff.ignoreSubmodules` setting, `.gitmodules` cannot override it.
STAY_OUTSIDE = "--ignore-submodules=dirty"
# The mode git gives a pointer to another repository's commit.
_POINTER = "160000"
_RAW = ("-r", "--raw", "--no-renames", "-z", STAY_OUTSIDE)
_CONFLICTS = "the branch and the base branch point this submodule to different commits"
_FILES = "files inside this submodule were added, changed, or deleted"
_REPOSITORY = "an untracked git repository"


class SubmoduleChangeError(ValueError):
    """The clone changes a submodule or holds a repository, so the issue stops.

    Agents' tools pass it on rather than report it to the agent.
    """

    def __init__(self, changes: Mapping[str, str], clone: PurePath) -> None:
        self.paths = tuple(sorted(changes))
        listed = "; ".join(f"{path}: {changes[path]}" for path in self.paths)
        super().__init__(
            f"Wonka cannot publish what is at these paths in {clone}: {listed}. "
            "It never changes a submodule, and git would commit a repository "
            "inside the clone without its files. The issue stopped: undo the "
            "change in the clone, or delete the issue's folder and branch to "
            "start over."
        )


def paths(git: Git) -> list[str]:
    """Return the paths of the clone's submodules, sorted.

    They come from the index, which holds the commit's tree and, during a merge
    or rebase, the other side's; `.gitmodules` can be missing or wrong.
    """
    return sorted(_staged(git))


def containing(path: str | PurePath, submodules: Iterable[str]) -> str | None:
    """Return the submodule that a path relative to the clone is, or is inside."""
    target = PurePosixPath(path)
    return next((name for name in submodules if target.is_relative_to(name)), None)


def _staged(git: Git) -> dict[str, bool]:
    """Return each submodule in the index, and whether its pointer conflicts."""
    found: dict[str, bool] = {}
    for entry in git("ls-files", "--stage", "-z").split("\0"):
        details, _, path = entry.partition("\t")
        if details.startswith(_POINTER):
            found[path] = details.split()[2] != "0"
    return found


def _pointer_changes(git: Git, *command: str) -> dict[str, str]:
    """Return the pointers a raw diff adds, moves, or removes, with which it did."""
    fields = git(*command).split("\0")
    changes: dict[str, str] = {}
    for details, path in zip(fields[::2], fields[1::2], strict=False):
        before, after = details.removeprefix(":").split()[:2]
        if before == after == _POINTER:
            changes[path] = "the commit this submodule points to changed"
        elif before == _POINTER:
            changes[path] = "this submodule was removed"
        elif after == _POINTER:
            changes[path] = "a submodule was added"
    return changes


def uncommitted(git: Git, clone: Path, trusted: Iterable[str]) -> dict[str, str]:
    """Return the paths whose change stops the issue, each with what is wrong.

    A pointer counts unless it matches one of the `trusted` commits, such as
    HEAD or the other side of a merge in progress.
    """
    staged = _staged(git)
    differing: dict[str, str] | None = None
    for commit in trusted:
        found = _pointer_changes(git, "diff", *_RAW, commit, "--")
        differing = (
            found
            if differing is None
            else {path: found[path] for path in differing if path in found}
        )
    if differing is None:
        differing = dict.fromkeys(staged, "a submodule was added")
    changes = dict.fromkeys(_repositories(git, clone), _REPOSITORY) | differing
    for path, conflicts in staged.items():
        if conflicts:
            changes[path] = _CONFLICTS
        elif path not in changes and _changed_inside(git, clone, PurePosixPath(path)):
            changes[path] = _FILES
    return changes


def committed(git: Git, since: str, author: str) -> dict[str, str]:
    """Return the pointers that `author`'s commits after `since` change.

    Merge commits are left out, since they bring what the base branch changed;
    commits someone else wrote on the branch are theirs.
    """
    log = git("log", "--no-merges", "--format=%H %ae", f"{since}..HEAD")
    changes: dict[str, str] = {}
    for line in log.splitlines():
        commit, _, email = line.partition(" ")
        if email == author:
            changes |= _pointer_changes(
                git, "diff-tree", "--no-commit-id", *_RAW, commit
            )
    return changes


def remove_links(git: Git, clone: Path) -> None:
    """Remove links that replace a folder above a submodule.

    `git reset --hard` fails on one instead of putting the folder back.
    """
    for path in paths(git):
        # From the clone's root down, so nothing is reached through a link.
        for parent in reversed(PurePosixPath(path).parents):
            if (clone / parent).is_symlink():
                (clone / parent).unlink()
                break


def discard(git: Git, clone: Path) -> None:
    """Undo what `git reset --hard` and `git clean` leave of these changes.

    Those keep a repository made in a folder with tracked files, whose `.git`
    is removed here, and whatever is in a submodule's folder. A folder that
    changed is emptied, as in a new clone; an untouched checkout is kept.
    """
    for folder in _repositories(git, clone):
        _remove(clone, PurePosixPath(folder, ".git"))
    moved = _pointer_changes(git, "diff", *_RAW, "HEAD", "--")
    changed = [
        path
        for path in paths(git)
        if path in moved or _changed_inside(git, clone, PurePosixPath(path))
    ]
    for path in changed:
        _remove(clone, PurePosixPath(path))
    if changed:
        # Makes the empty folders again.
        git("reset", "--hard", "HEAD")


def _remove(clone: Path, path: PurePosixPath) -> None:
    """Remove a file or folder of the clone, reached through no link."""
    confined.check_folder(clone, clone / path.parent)
    target = clone / path
    if target.is_dir() and not target.is_symlink():
        shutil.rmtree(target)
    else:
        target.unlink(missing_ok=True)


def _repositories(git: Git, clone: Path) -> set[str]:
    """Return the folders that hold a repository git neither tracks nor ignores."""
    names = git("ls-files", "--cached", "--others", "--exclude-standard", "-z")
    found: set[str] = set()
    folders: set[str] = set()
    for name in names.split("\0"):
        if name.endswith("/"):
            # The only folders git lists here are repositories.
            found.add(name.rstrip("/"))
        folder = name.rstrip("/").rpartition("/")[0]
        while folder and folder not in folders:
            folders.add(folder)
            folder = folder.rpartition("/")[0]
    # In a folder with tracked files, git lists the files and not the repository.
    return found | {folder for folder in folders if _is_repository(clone, folder)}


def _is_repository(clone: Path, folder: str) -> bool:
    """Whether a folder reached through no link has a `.git` that is a repository."""
    if not os.path.lexists(clone / folder / ".git"):
        return False
    git = PurePosixPath(folder, ".git")
    return (
        "HEAD" in confined.folder_names(clone, git)
        or confined.read_bytes(clone, git) is not None
    )


def _changed_inside(git: Git, clone: Path, folder: PurePosixPath) -> bool:
    """Whether a submodule's folder holds anything but its commit's files.

    A submodule that is not checked out holds no file at all.
    """
    names = confined.folder_names(clone, folder)
    if ".git" not in names:
        return bool(names) and _holds_files(clone / folder)
    directory = _made_by_git(clone, folder)
    if directory is None:
        return True
    inside = partial(
        git, "-C", str(clone / folder), f"--git-dir={directory}", "--work-tree=."
    )
    if inside("status", "--porcelain", "--untracked-files=all", STAY_OUTSIDE):
        return True
    return any(_changed_inside(git, clone, folder / name) for name in _staged(inside))


def _made_by_git(clone: Path, folder: PurePosixPath) -> Path | None:
    """Return the repository of a checked out submodule, when git made it.

    Git keeps it under the clone's own `.git` and leaves a file that names it.
    Code run in the clone can write any other, and configure it to run programs.
    """
    text = confined.read_text(clone, folder / ".git") or ""
    if not text.startswith("gitdir: "):
        return None
    named = os.path.normpath(clone / folder / text.removeprefix("gitdir: ").strip())
    directory = Path(named)
    return directory if directory.is_relative_to(clone / ".git" / "modules") else None


def _holds_files(folder: Path) -> bool:
    unreadable: list[OSError] = []
    held = any(
        # A link to a folder, which `walk` lists as one and does not enter, counts.
        files or any(Path(parent, name).is_symlink() for name in folders)
        for parent, folders, files in os.walk(folder, onerror=unreadable.append)
    )
    return held or bool(unreadable)

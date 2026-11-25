"""Paths no change of Wonka's may publish, and how to find changes to them.

Agents' tools refuse to write these paths, but installs, test runs and
guideline commands run repository code that can write the whole clone. So the
clone is checked again after such code runs and before anything is staged,
committed or pushed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import PurePath, PurePosixPath

# GitHub Actions workflows run with the repository's secrets and tokens.
PROTECTED_FOLDERS = (PurePosixPath(".github", "workflows"),)
# Pathspecs for git: from the clone's root, with no wildcards.
PATHSPECS = tuple(f":(top,literal){folder}" for folder in PROTECTED_FOLDERS)
Git = Callable[..., str]


class ProtectedChangeError(ValueError):
    """Code run in the clone changed a protected path, so the issue stops.

    Agents' tools pass it on rather than report it to the agent.
    """

    def __init__(self, paths: Sequence[str], clone: PurePath) -> None:
        self.paths = tuple(paths)
        super().__init__(
            f"Protected path(s) changed in {clone}: {', '.join(self.paths)}. "
            "Wonka never stages, commits or pushes a change under "
            f"{', '.join(map(str, PROTECTED_FOLDERS))}, and agents cannot make "
            "one, so code run in the clone (an install, a test run or a "
            "guideline command) did. The issue stopped: inspect the change, "
            "then undo it in the clone, or delete the issue's folder and branch "
            "to start over."
        )


def is_protected(path: str | PurePath) -> bool:
    """Whether a path relative to the clone is, or is inside, a protected folder."""
    parts = PurePosixPath(path).parts
    return any(
        parts[: len(folder.parts)] == folder.parts for folder in PROTECTED_FOLDERS
    )


def _names(output: str) -> set[str]:
    return {name for name in output.split("\0") if name}


def uncommitted(git: Git, trusted: Iterable[str]) -> set[str]:
    """Return the protected paths that staging every change would change.

    A path counts unless it matches one of the `trusted` commits, such as HEAD
    or the other side of a merge in progress. A new file counts whatever they
    hold; with no trusted commit, as before the first one, every file does.
    """
    differing: set[str] | None = None
    for commit in trusted:
        found = _names(
            git("diff", "--no-renames", "--name-only", "-z", commit, "--", *PATHSPECS)
        )
        differing = found if differing is None else differing & found
    if differing is None:
        differing = _names(git("ls-files", "--cached", "-z", "--", *PATHSPECS))
    untracked = git(
        "ls-files", "--others", "--exclude-standard", "-z", "--", *PATHSPECS
    )
    return differing | _names(untracked)


def committed(git: Git, since: str, author: str) -> set[str]:
    """Return the protected paths that `author`'s commits after `since` change.

    Merge commits are left out, since they bring what the base branch changed;
    commits someone else wrote on the branch are theirs.
    """
    log = git(
        "log",
        "--no-merges",
        "--full-history",
        "--format=%H %ae",
        f"{since}..HEAD",
        "--",
        *PATHSPECS,
    )
    paths: set[str] = set()
    for line in log.splitlines():
        commit, _, email = line.partition(" ")
        if email != author:
            continue
        paths |= _names(
            git(
                "diff-tree",
                "-r",
                "--no-commit-id",
                "--no-renames",
                "--name-only",
                "-z",
                commit,
                "--",
                *PATHSPECS,
            )
        )
    return paths

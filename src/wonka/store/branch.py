"""The database a Wonka run from a branch's checkout uses: the live one or a copy.

A Wonka run from a git checkout on a branch other than `main` never upgrades
the live database, which the Wonka installed from `main` would then refuse.
When the live database is behind the branch's head revision, the branch works
on a checked copy beside it, named after the branch, and keeps using that
copy on later runs. A detached HEAD counts as a branch. `--live-db` turns
this off, as does running from `main` or from an installed package.
"""

from __future__ import annotations

import re
import sys
import threading
from pathlib import Path

import wonka
from wonka.store import schema

MAIN = "main"
# The `wonka` package that runs: `<checkout>/src/wonka` in a checkout.
PACKAGE = Path(wonka.__file__).resolve().parent

_live = False
_announced: set[Path] = set()
_guard = threading.Lock()


def use_live(live: bool) -> None:
    """Make every store of this process use the live database, as `--live-db`."""
    global _live
    _live = live


def checkout() -> Path | None:
    """The git checkout the running package was loaded from, if any.

    An editable install or `uv run` in a checkout or worktree loads it from
    `<checkout>/src/wonka`; an installed package lives in `site-packages`.
    """
    root = PACKAGE.parent.parent
    return root if (root / ".git").exists() else None


def _git_folder(root: Path) -> Path:
    """The git folder of the checkout at `root`, a worktree's own included."""
    dot = root / ".git"
    if dot.is_dir():
        return dot
    text = dot.read_text(encoding="utf-8").strip()
    prefix = "gitdir:"
    if not text.startswith(prefix):
        raise ValueError(f"{dot} names no git folder: {text!r}.")
    folder = Path(text.removeprefix(prefix).strip())
    return folder if folder.is_absolute() else root / folder


def branch(root: Path) -> str:
    """The branch checked out at `root`; `detached-<commit>` for a detached HEAD."""
    head = (_git_folder(root) / "HEAD").read_text(encoding="utf-8").strip()
    prefix = "ref: refs/heads/"
    if head.startswith(prefix):
        return head.removeprefix(prefix)
    return f"detached-{head[:12]}"


def copy_path(live: Path, name: str) -> Path:
    """Where branch `name` keeps its copy of the live database at `live`.

    The name never matches `<live>.v<revision>.backup`, the backups' pattern.
    """
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")
    return live.with_name(f"{live.name}.branch-{safe}")


def database(live: Path) -> Path:
    """The database to use in place of the live one at `live`.

    It is the branch's copy when Wonka runs from a branch's checkout and the
    copy exists, or the live database is behind the branch's head, which this
    call copies then. Otherwise it is the live one: from `main`, an installed
    package, with `--live-db`, or when the live database is at the head, or
    newer, which the store refuses as it does today.
    """
    if _live:
        return live
    root = checkout()
    if root is None:
        return live
    name = branch(root)
    if name == MAIN:
        return live
    copy = copy_path(live, name)
    if not copy.exists():
        revision = schema.current(live)
        if revision == schema.head() or schema.newer(revision):
            return live
        # A missing live database has nothing to copy: the store creates
        # the branch's own.
        if live.exists():
            schema.copy_once(live, copy)
    _announce(copy, name, live)
    return copy


def _announce(copy: Path, name: str, live: Path) -> None:
    """Say once per process which copy the branch uses."""
    with _guard:
        if copy in _announced:
            return
        _announced.add(copy)
    print(
        f"wonka: branch {name} uses its own database, {copy}; "
        f"--live-db uses {live} and upgrades it.",
        file=sys.stderr,
    )

"""The database a Wonka run from a branch's checkout uses: the live one or a copy.

In dev mode (`WONKA_DEV=1`), a Wonka run from a git checkout on a branch
other than `main` never upgrades the live database, which the Wonka
installed from `main` would then refuse. When the live database is behind the
branch's head revision, the branch works on a checked copy beside it, named
after the branch, and keeps using that copy on later runs. A detached HEAD
counts as a branch. Without dev mode, from `main`, or from an installed
package, every store uses the live database.
"""

from __future__ import annotations

import re
import sys
import threading
from pathlib import Path

import wonka
from wonka.store import schema

MAIN = "main"
# The environment variable that turns dev mode on.
DEV = "WONKA_DEV"
_ON = frozenset({"1", "true"})
_OFF = frozenset({"", "0", "false"})
# The `wonka` package that runs: `<checkout>/src/wonka` in a checkout.
PACKAGE = Path(wonka.__file__).resolve().parent

_dev = False
_announced: set[Path] = set()
_guard = threading.Lock()


def dev_mode(value: str | None) -> bool:
    """Whether `value`, that of `WONKA_DEV`, turns dev mode on.

    Unset, empty, `0`, and `false` leave it off; any value but those and
    `1` and `true` is refused, case aside.
    """
    word = (value or "").strip().lower()
    if word in _ON:
        return True
    if word in _OFF:
        return False
    raise ValueError(f"{DEV}={value!r} is neither 1, true, 0, false, nor empty.")


def use_branch_copies(dev: bool) -> None:
    """Let the stores of this process use a branch's copy, as dev mode does."""
    global _dev
    _dev = dev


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
    call copies then. Otherwise it is the live one: without dev mode, from
    `main` or an installed package, or when the live database is at the head,
    or newer, which the store refuses as it does today.
    """
    if not _dev:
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
        f"wonka: branch {name} uses its own database, {copy}, not {live}; "
        f"unset {DEV} to use {live}.",
        file=sys.stderr,
    )

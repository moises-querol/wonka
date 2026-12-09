"""Show, upgrade, or downgrade the schema of the workspace's database.

A store upgrades an older database by itself when it opens it, so `upgrade`
is needed only to upgrade ahead of that, or to a revision short of the head.
A downgrade sticks once the older Wonka is installed, since a newer one
upgrades the database again when it next opens it.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from wonka.settings import workspace_root
from wonka.setup import command as setup_command
from wonka.store import branch, schema
from wonka.store.sqlite import DATABASE, SQLiteStore


def _store(args: argparse.Namespace) -> SQLiteStore:
    """The store of `--workspace`, or of the configured workspace.

    Its database is the one every other command uses: a branch's copy when
    `branch.database` chooses one.
    """
    folder = Path(args.workspace or workspace_root()).expanduser()
    return SQLiteStore(branch.database(folder / DATABASE))


def _named(revision: str | None) -> str:
    return "base (no schema)" if revision is None else revision


def current(args: argparse.Namespace) -> int:
    """Print the database's schema revision and the head this Wonka knows."""
    path = _store(args).path
    revision = schema.current(path)
    known = {step.id for step in schema.history()}
    note = ""
    if revision is not None and revision not in known:
        note = " (newer than this Wonka knows)"
    elif revision != schema.head():
        note = " (older: Wonka upgrades it when it next opens it)"
    print(f"Database: {path}")
    print(f"Revision: {_named(revision)}{note}")
    print(f"Head:     {schema.head()}")
    return 0


def history(args: argparse.Namespace) -> int:
    """Print the revisions, oldest first, marking the database's."""
    revision = schema.current(_store(args).path)
    lines = [("base", "No schema", revision is None)]
    lines += [(step.id, step.summary, step.id == revision) for step in schema.history()]
    width = max(len(name) for name, _, _ in lines)
    for name, summary, here in lines:
        mark = "*" if here else " "
        suffix = "  (current)" if here else ""
        print(f"{mark} {name:<{width}}  {summary}{suffix}")
    return 0


def upgrade(args: argparse.Namespace) -> int:
    """Upgrade the schema to the head, or to the revision given."""
    store = _store(args)
    before = schema.current(store.path)
    store.upgrade(args.revision)
    after = schema.current(store.path)
    if after == before:
        print(f"{store.path} is at schema revision {_named(after)} already.")
        return 0
    print(f"Upgraded {store.path} from {_named(before)} to {_named(after)}.")
    if before is not None:
        print(f"The copy from before is at {schema.backup_path(store.path, before)}.")
    return 0


def downgrade(args: argparse.Namespace) -> int:
    """Downgrade the schema to an older revision, once confirmed."""
    store = _store(args)
    revision = schema.current(store.path)
    steps = schema.undone(store.path, revision, args.revision)
    backup = schema.backup_path(store.path, steps[0].id)
    print(
        f"This downgrades {store.path} from schema revision {steps[0].id} to "
        f"{_named(None if args.revision == 'base' else args.revision)}, undoing:"
    )
    for step in steps:
        print(f"  {step.id}  {step.summary}")
    print(
        "It drops what the older schema cannot hold, such as the data of a "
        f"column it lacks, after copying the database to {backup}.\n"
        "Stop `wonka serve` and the timers first, and install the older Wonka "
        "next: a newer one upgrades the database again when it opens it."
    )
    if not args.yes:
        if not setup_command.terminal():
            raise ValueError(
                "A downgrade needs confirming: run it on a terminal, or pass --yes."
            )
        if not setup_command.confirm("Downgrade the database?"):
            print("Nothing changed.")
            return 1
    backup = store.downgrade(args.revision)
    after = schema.current(store.path)
    print(f"Downgraded {store.path} to {_named(after)}.")
    print(f"The copy from before is at {backup}.")
    return 0


def add_parser(
    commands: argparse._SubParsersAction[argparse.ArgumentParser],
    parents: list[argparse.ArgumentParser],
    summary: str,
) -> None:
    """Add `wonka db` and its subcommands to the CLI's `commands`."""
    workspace = argparse.ArgumentParser(add_help=False)
    workspace.add_argument(
        "--workspace",
        metavar="PATH",
        help="the workspace whose database to use; the configured one by default",
    )
    parents = [*parents, workspace]
    db = commands.add_parser("db", help=summary, description=summary)
    actions = db.add_subparsers(
        dest="db_command",
        metavar="<action>",
        required=True,
        parser_class=argparse.ArgumentParser,
    )
    shown = actions.add_parser(
        "current", parents=parents, help="print the database's revision and the head"
    )
    shown.set_defaults(handler=current)
    listed = actions.add_parser(
        "history",
        parents=parents,
        help="list the revisions, oldest first, marking the database's",
    )
    listed.set_defaults(handler=history)
    upgraded = actions.add_parser(
        "upgrade", parents=parents, help="upgrade to the head, or to a revision"
    )
    upgraded.add_argument(
        "revision", nargs="?", default="head", help="the revision; head by default"
    )
    upgraded.set_defaults(handler=upgrade)
    downgraded = actions.add_parser(
        "downgrade",
        parents=parents,
        help="downgrade to an older revision, or base, which drops the schema",
    )
    downgraded.add_argument("revision", help="an older revision, or base")
    downgraded.add_argument(
        "--yes", action="store_true", help="downgrade without asking to confirm"
    )
    downgraded.set_defaults(handler=downgrade)

"""The SQLite store's schema revision, its upgrades and downgrades, and safeguards.

Alembic keeps the schema's revisions in `migrations/versions/`, and a
database records the one it reached in `alembic_version`. A store upgrades an
older database once, when it first opens it in a process, and every
transaction after that checks the revision again, so a process that a newer
Wonka overtook stops with `SchemaChangedError` instead of writing rows of a
shape it does not know. `wonka db` upgrades or downgrades it on request,
with the same safeguards: no issue is held meanwhile, a checked copy is made
first, and all of its steps run in one transaction.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from contextlib import closing, suppress
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import NamedTuple

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext, MigrationInfo
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.pool import NullPool

from wonka.store.flock import steps_finished, upgrade_announced
from wonka.store.store import SchemaChangedError

# A writer waits this long for another one to finish before it fails.
BUSY_SECONDS = 30.0
# Alembic's environment and template, shipped inside the package.
SCRIPTS = Path(__file__).with_name("migrations")
# The folders Alembic reads revisions from; tests add folders of their own.
VERSION_LOCATIONS: tuple[Path, ...] = (SCRIPTS / "versions",)


def _config(locations: tuple[Path, ...]) -> Config:
    """Alembic's configuration, built here: the store never reads alembic.ini."""
    config = Config()
    config.set_main_option("path_separator", "os")
    config.set_main_option("script_location", str(SCRIPTS).replace("%", "%%"))
    config.set_main_option(
        "version_locations",
        ":".join(str(location).replace("%", "%%") for location in locations),
    )
    return config


@cache
def _script(locations: tuple[Path, ...]) -> ScriptDirectory:
    """The revisions in `locations`, read once per process."""
    return ScriptDirectory.from_config(_config(locations))


@cache
def _known(locations: tuple[Path, ...]) -> tuple[str, frozenset[str]]:
    """The head revision of `locations`, and every revision they hold."""
    script = _script(locations)
    head = script.get_current_head()
    if head is None:
        raise ValueError(f"No schema revision in {', '.join(map(str, locations))}.")
    return head, frozenset(step.revision for step in script.walk_revisions())


def head() -> str:
    """The revision the latest schema change takes the database to."""
    return _known(VERSION_LOCATIONS)[0]


def connect(path: Path) -> sqlite3.Connection:
    """A connection in autocommit, so each transaction begins where it says."""
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=BUSY_SECONDS, isolation_level=None)
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _on_connect(connection: sqlite3.Connection, _record: object) -> None:
    # pysqlite would commit before DDL and begin only before DML; in
    # autocommit, the transaction is the one `_on_begin` begins.
    connection.isolation_level = None
    # A batch operation copies a table, then drops the old one, which with
    # foreign keys on would delete or refuse the rows that point at it.
    # `check_foreign_keys` checks them all before the transaction commits.
    connection.execute("PRAGMA foreign_keys = OFF")


def _on_begin(connection: Connection) -> None:
    connection.exec_driver_sql("BEGIN IMMEDIATE")


def engine(url: str) -> Engine:
    """An engine for Alembic whose transactions hold DDL too.

    Each transaction takes the write lock as it begins, and no connection
    stays open after its last use. Foreign keys are not enforced on its
    connections, so revisions call `check_foreign_keys` before they commit.
    """
    database = create_engine(
        url, poolclass=NullPool, connect_args={"timeout": BUSY_SECONDS}
    )
    event.listen(database, "connect", _on_connect)
    event.listen(database, "begin", _on_begin)
    return database


def check_foreign_keys(connection: Connection) -> None:
    """Raise unless every foreign key in the database points at a row."""
    broken = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
    if broken:
        found = ", ".join(f"{row[0]} row {row[1]} -> {row[2]}" for row in broken[:5])
        raise ValueError(f"Foreign keys point at missing rows: {found}.")


def _stored_revision(connection: sqlite3.Connection) -> str | None:
    """The revision the database records; None for one without a schema yet."""
    table = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'alembic_version'"
    ).fetchone()
    if table is None:
        return None
    row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
    return None if row is None else str(row[0])


def _changed(path: Path, revision: str | None) -> SchemaChangedError:
    latest, known = _known(VERSION_LOCATIONS)
    if revision is not None and revision not in known:
        return SchemaChangedError(
            f"{path} has schema revision {revision}, newer than revision {latest} "
            "this Wonka reads: a newer Wonka upgraded it. Upgrade Wonka to that "
            "version and run it again."
        )
    stored = "no schema" if revision is None else f"schema revision {revision}"
    return SchemaChangedError(
        f"{path} has {stored}, older than revision {latest} this Wonka reads: "
        "it changed while Wonka ran, as `wonka db downgrade` changes it. Run "
        "Wonka again to upgrade it, or install the older Wonka that reads it."
    )


def check_version(connection: sqlite3.Connection, path: Path) -> None:
    """Raise `SchemaChangedError` unless the database is at the head revision.

    Called first in each transaction, so the check and the rows the
    transaction reads or writes are of the same schema.
    """
    revision = _stored_revision(connection)
    if revision != head():
        raise _changed(path, revision)


def newer(revision: str | None) -> bool:
    """Whether `revision` is one this Wonka does not know: a newer one's."""
    return revision is not None and revision not in _known(VERSION_LOCATIONS)[1]


class Revision(NamedTuple):
    """One schema revision: its id, and the summary its file starts with."""

    id: str
    summary: str


def history() -> list[Revision]:
    """The revisions this Wonka knows, oldest first."""
    steps = reversed(list(_script(VERSION_LOCATIONS).walk_revisions()))
    return [Revision(step.revision, step.doc) for step in steps]


def current(path: Path) -> str | None:
    """The revision the database at `path` records; None without a schema."""
    if not path.exists():
        return None
    with closing(sqlite3.connect(path, timeout=BUSY_SECONDS)) as connection:
        return _stored_revision(connection)


def _resolve(target: str) -> str | None:
    """The revision `target` names: an id, `head`, or `base` (None)."""
    if target == "base":
        return None
    if target == "head":
        return head()
    if target not in _known(VERSION_LOCATIONS)[1]:
        known = ", ".join(revision.id for revision in history())
        raise ValueError(
            f"No schema revision {target}: this Wonka knows {known}, head, and base."
        )
    return target


def _position(revision: str | None) -> int:
    """How far along the line of revisions `revision` is; base is -1."""
    if revision is None:
        return -1
    return [step.id for step in history()].index(revision)


def _named(revision: str | None) -> str:
    return "no schema" if revision is None else f"schema revision {revision}"


def migrate(
    path: Path, locks: Path, holds_issue: Callable[[], bool], target: str = "head"
) -> None:
    """Bring the schema up to `target`, the head revision by default.

    It refuses a newer revision, and one past `target`, which only a
    downgrade takes back. An upgrade first announces itself on the lock
    files in `locks` and waits until no process holds an issue, so no step
    runs while the schema changes. It then reads the revision again, as
    another process may have upgraded meanwhile, copies a database that held
    data beside itself and checks the copy, and runs every pending revision in
    one transaction, so a revision that fails leaves the database as it was.
    A process calls it before it holds any issue: `holds_issue` says whether
    it does, which would make it wait on itself.
    """
    goal = _resolve(target)
    with closing(connect(path)) as connection:
        revision = _stored_revision(connection)
    if newer(revision):
        raise _changed(path, revision)
    if revision == goal:
        return
    if _position(revision) > _position(goal):
        raise ValueError(
            f"{path} has {_named(revision)}, past {target}: only "
            f"`wonka db downgrade {target}` takes it back."
        )
    if holds_issue():
        raise RuntimeError(
            f"{path}: this process holds an issue, so it cannot upgrade the "
            "schema; a store upgrades it when it first opens, before any hold."
        )
    with upgrade_announced(locks):
        # Another process may have upgraded since the read above: then there
        # is nothing to wait for running steps for.
        with closing(connect(path)) as connection:
            revision = _stored_revision(connection)
            if not newer(revision) and _position(revision) >= _position(goal):
                return
            if revision is None:
                # WAL is kept in the file, so it is set once, as the database
                # is created; a process that is not first would find it locked.
                connection.execute("PRAGMA journal_mode = WAL")
        with steps_finished(locks):
            _upgrade(path, goal)


def _upgrade(path: Path, goal: str | None) -> None:
    """Run the revisions up to `goal` in one transaction holding the write lock."""
    database = engine(f"sqlite:///{path}")
    try:
        with database.begin() as connection:
            revision = MigrationContext.configure(connection).get_current_revision()
            if newer(revision):
                raise _changed(path, revision)
            if _position(revision) >= _position(goal):
                return
            if revision is not None:
                back_up(path, revision)
            _run_revisions(path, connection, revision, goal)
    finally:
        database.dispose()


def downgrade(
    path: Path, locks: Path, target: str, holds_issue: Callable[[], bool]
) -> Path:
    """Take the schema back to `target`, an older revision or `base`.

    It waits as an upgrade does, until no process holds an issue, copies the
    database beside itself and checks the copy, then runs the `downgrade()`
    of every revision after `target`, newest first, in one transaction, so
    one that fails leaves the database as it was. Returns the copy's path.
    A store that opens the database upgrades it again, so a downgrade sticks
    once the older Wonka is installed.
    """
    goal = _resolve(target)
    if holds_issue():
        raise RuntimeError(
            f"{path}: this process holds an issue, so it cannot downgrade the "
            "schema; downgrade it before any hold."
        )
    with upgrade_announced(locks), steps_finished(locks):
        database = engine(f"sqlite:///{path}")
        try:
            with database.begin() as connection:
                context = MigrationContext.configure(connection)
                revision = context.get_current_revision()
                # The newest one undone is the database's revision.
                newest = undone(path, revision, target)[0].id
                backup = back_up(path, newest, change="downgraded")
                _run_revisions(path, connection, revision, goal)
        finally:
            database.dispose()
    return backup


def undone(path: Path, revision: str | None, target: str) -> list[Revision]:
    """The revisions a downgrade from `revision` to `target` undoes, newest first.

    Raises for a target this Wonka does not know or not below `revision`,
    and for a revision a newer Wonka made.
    """
    goal = _resolve(target)
    if newer(revision):
        raise _changed(path, revision)
    if revision is None or _position(goal) >= _position(revision):
        raise ValueError(
            f"{path} has {_named(revision)}, so there is nothing to downgrade to "
            f"{target}: a downgrade goes to an older revision."
        )
    steps = history()[_position(goal) + 1 : _position(revision) + 1]
    return list(reversed(steps))


def _run_revisions(
    path: Path, connection: Connection, revision: str | None, goal: str | None
) -> None:
    """Run the revisions from `revision` to `goal`, up or down, in one transaction.

    `connection` is in the transaction already, which every step shares.
    """
    upward = _position(goal) > _position(revision)
    applied: list[MigrationInfo] = []

    def record(*, step: MigrationInfo, **_: object) -> None:
        applied.append(step)

    config = _config(VERSION_LOCATIONS)
    config.attributes["connection"] = connection
    config.attributes["on_version_apply"] = record
    target = goal or "base"
    try:
        if upward:
            command.upgrade(config, target)
        else:
            command.downgrade(config, target)
    except Exception as error:
        script = _script(VERSION_LOCATIONS)
        if upward:
            steps = list(
                reversed(list(script.iterate_revisions(target, revision or "base")))
            )
        else:
            steps = list(script.iterate_revisions(revision, target))
        failed = steps[min(len(applied), len(steps) - 1)]
        what = "schema revision" if upward else "the downgrade of schema revision"
        raise ValueError(
            f"{path}: {what} {failed.revision} ({failed.doc}) failed, so "
            f"the database was left as it was: {error}"
        ) from error


def backup_path(path: Path, revision: str) -> Path:
    """Where a change copies the database at `path` from schema `revision`."""
    return path.with_name(f"{path.name}.v{revision}.backup")


def backups(path: Path) -> list[Path]:
    """Every copy changes made of the database at `path`, by name."""
    return sorted(path.parent.glob(f"{path.name}.v*.backup"))


def forget_backups(path: Path, before: datetime | None) -> list[str]:
    """Delete the copies of the database at `path` written before `before`,
    or every one when it is None; return their paths."""
    deleted = []
    for backup in backups(path):
        written = datetime.fromtimestamp(backup.stat().st_mtime, UTC)
        if before is not None and written >= before:
            continue
        _discard(backup)
        deleted.append(str(backup))
    return deleted


def _copy(path: Path, target: Path) -> None:
    """Copy the database at `path` to `target`, as it is now.

    The copy reads through its own connection, which WAL lets read while the
    upgrade holds the write lock; the upgrade's connection cannot copy itself
    while it holds that lock.
    """
    with (
        closing(sqlite3.connect(path, timeout=BUSY_SECONDS)) as source,
        closing(sqlite3.connect(target)) as copy,
    ):
        source.backup(copy)


def _problem(target: Path) -> str | None:
    """What `PRAGMA quick_check` finds wrong with the copy, or None."""
    try:
        with closing(sqlite3.connect(target)) as copy:
            rows = copy.execute("PRAGMA quick_check").fetchall()
    except sqlite3.DatabaseError as error:
        return str(error)
    found = [str(row[0]) for row in rows]
    return None if found == ["ok"] else "; ".join(found)


def back_up(path: Path, revision: str, change: str = "upgraded") -> Path:
    """Copy the database before a change from `revision`, and check the copy.

    A copy that fails `PRAGMA quick_check` is deleted, and the upgrade or
    downgrade stops before it changes anything, so none runs without a good
    copy. `change` says which, for the error.
    """
    target = backup_path(path, revision)
    _copy(path, target)
    problem = _problem(target)
    if problem is not None:
        _discard(target)
        raise ValueError(
            f"The copy of {path} at {target} failed its check ({problem}), so it "
            f"was deleted and the schema was not {change}. Free some disk space "
            "or check the disk, then run Wonka again."
        )
    return target


def _discard(target: Path) -> None:
    """Delete the database at `target` and the files SQLite keeps beside it."""
    for leftover in (
        target,
        *(target.with_name(target.name + suffix) for suffix in ("-wal", "-shm")),
    ):
        leftover.unlink(missing_ok=True)


def copy_once(path: Path, target: Path) -> None:
    """Copy the database at `path` to `target`, unless `target` exists by then.

    The copy is made and checked under a name of this process's, then linked
    to `target`, which fails if another process linked its copy first: no
    process opens half a copy, or one that another replaced.
    """
    partial = target.with_name(f"{target.name}.{os.getpid()}.partial")
    try:
        _copy(path, partial)
        problem = _problem(partial)
        if problem is not None:
            raise ValueError(
                f"The copy of {path} for {target} failed its check ({problem}), "
                "so it was deleted. Free some disk space or check the disk, "
                "then run Wonka again."
            )
        # Another process may have linked its copy first.
        with suppress(FileExistsError):
            os.link(partial, target)
    finally:
        _discard(partial)

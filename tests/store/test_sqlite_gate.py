"""How an upgrade of the schema and the holds of issues wait for each other.

Each runs as it would in separate processes, on real `flock`s: an issue is
held in a spawned process, or on another thread with its own lock files open.
"""

from __future__ import annotations

import multiprocessing
import sqlite3
import threading
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from revisions import HEAD, NEXT

from wonka.git import IssueReference
from wonka.store import schema
from wonka.store.flock import schema_exclusive
from wonka.store.sqlite import SQLiteStore

if TYPE_CHECKING:
    from multiprocessing.synchronize import Event

ISSUE = IssueReference("acme", "widgets", 42)
OTHER = IssueReference("acme", "widgets", 7)
SLUG = "acme/widgets"
# How long a process waits for the others, so one that died fails the test.
_TIMEOUT_SECONDS = 30
# How long a blocked call is given to show it waits rather than goes on.
_WAIT_SECONDS = 0.5


# The `add_revision` fixture: id, the revision before, summary, upgrade body.
AddRevision = Callable[[str, str, str, str], None]


def _revision(path: Path) -> str:
    with closing(sqlite3.connect(path)) as connection:
        (revision,) = connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()
    return str(revision)


def _add_revision(add_revision: AddRevision) -> None:
    add_revision(
        NEXT,
        HEAD,
        "note baselines",
        'op.execute("ALTER TABLE baselines ADD COLUMN note TEXT")',
    )


def _hold_until(store: SQLiteStore, holding: Event, release: Event) -> None:
    with store.hold(ISSUE):
        holding.set()
        release.wait(_TIMEOUT_SECONDS)


def _in_thread(
    target: Callable[[], object],
) -> tuple[threading.Thread, list[BaseException]]:
    """Run `target` on a thread; the list gets what it raised, if anything."""
    raised: list[BaseException] = []

    def run() -> None:
        try:
            target()
        except BaseException as error:
            raised.append(error)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, raised


def test_an_upgrade_waits_for_an_issue_another_process_holds(
    tmp_path: Path, add_revision: AddRevision
) -> None:
    path = tmp_path / "wonka.db"
    holder_store = SQLiteStore(path)
    holder_store.save_baseline(SLUG, "abc")
    context = multiprocessing.get_context("spawn")
    holding, release = context.Event(), context.Event()
    holder = context.Process(
        target=_hold_until, args=(holder_store, holding, release), daemon=True
    )
    holder.start()
    assert holding.wait(_TIMEOUT_SECONDS)
    _add_revision(add_revision)

    upgrade, raised = _in_thread(lambda: SQLiteStore(path).baseline(SLUG))
    upgrade.join(_WAIT_SECONDS)

    assert upgrade.is_alive()
    assert _revision(path) == HEAD
    release.set()
    holder.join(_TIMEOUT_SECONDS)
    upgrade.join(_TIMEOUT_SECONDS)
    assert not upgrade.is_alive()
    assert raised == []
    assert _revision(path) == NEXT


def test_a_downgrade_waits_for_an_issue_another_process_holds(
    tmp_path: Path,
) -> None:
    path = tmp_path / "wonka.db"
    holder_store = SQLiteStore(path)
    holder_store.save_baseline(SLUG, "abc")
    context = multiprocessing.get_context("spawn")
    holding, release = context.Event(), context.Event()
    holder = context.Process(
        target=_hold_until, args=(holder_store, holding, release), daemon=True
    )
    holder.start()
    assert holding.wait(_TIMEOUT_SECONDS)

    downgrade, raised = _in_thread(lambda: SQLiteStore(path).downgrade("base"))
    downgrade.join(_WAIT_SECONDS)

    assert downgrade.is_alive()
    assert _revision(path) == schema.head()
    release.set()
    holder.join(_TIMEOUT_SECONDS)
    downgrade.join(_TIMEOUT_SECONDS)
    assert not downgrade.is_alive()
    assert raised == []
    assert schema.current(path) is None


def test_a_new_hold_waits_while_an_upgrade_is_announced(
    tmp_path: Path, add_revision: AddRevision
) -> None:
    """An upgrade waiting for one holder keeps a new holder out until it ends."""
    path = tmp_path / "wonka.db"
    holder_store = SQLiteStore(path)
    holder_store.save_baseline(SLUG, "abc")
    late = SQLiteStore(path)
    late.baseline(SLUG)  # opened before the upgrade, so it does not upgrade
    context = multiprocessing.get_context("spawn")
    holding, release = context.Event(), context.Event()
    holder = context.Process(
        target=_hold_until, args=(holder_store, holding, release), daemon=True
    )
    holder.start()
    assert holding.wait(_TIMEOUT_SECONDS)
    _add_revision(add_revision)
    upgrade, upgrade_raised = _in_thread(lambda: SQLiteStore(path).baseline(SLUG))
    upgrade.join(_WAIT_SECONDS)
    entered: list[str] = []

    def hold_other() -> None:
        with late.hold(OTHER):
            entered.append(_revision(path))

    hold, hold_raised = _in_thread(hold_other)
    hold.join(_WAIT_SECONDS)

    assert hold.is_alive()
    assert entered == []
    release.set()
    holder.join(_TIMEOUT_SECONDS)
    upgrade.join(_TIMEOUT_SECONDS)
    hold.join(_TIMEOUT_SECONDS)
    assert (upgrade_raised, hold_raised) == ([], [])
    assert entered == [NEXT]


def test_a_hold_waits_for_an_upgrade_under_way(tmp_path: Path) -> None:
    path = tmp_path / "wonka.db"
    store = SQLiteStore(path)
    store.save_baseline(SLUG, "abc")
    upgrading, done = threading.Event(), threading.Event()

    def upgrade() -> None:
        with schema_exclusive(tmp_path / "locks"):
            upgrading.set()
            done.wait(_TIMEOUT_SECONDS)

    upgrader, _ = _in_thread(upgrade)
    assert upgrading.wait(_TIMEOUT_SECONDS)
    entered = threading.Event()

    def hold() -> None:
        with store.hold(ISSUE):
            entered.set()

    holder, raised = _in_thread(hold)

    assert not entered.wait(_WAIT_SECONDS)
    done.set()
    assert entered.wait(_TIMEOUT_SECONDS)
    upgrader.join(_TIMEOUT_SECONDS)
    holder.join(_TIMEOUT_SECONDS)
    assert raised == []


def test_a_process_holding_an_issue_refuses_to_upgrade_instead_of_waiting(
    tmp_path: Path, add_revision: AddRevision
) -> None:
    """Its own hold would keep its upgrade waiting for ever."""
    path = tmp_path / "wonka.db"
    store = SQLiteStore(path)
    store.save_baseline(SLUG, "abc")

    with store.hold(ISSUE):
        _add_revision(add_revision)
        with pytest.raises(RuntimeError, match="holds an issue"):
            SQLiteStore(path).baseline(SLUG)


def test_holds_go_on_together_with_no_upgrade(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "wonka.db")

    with store.hold(ISSUE), store.hold(OTHER):
        assert store.held(ISSUE)
        assert store.held(OTHER)


def test_an_upgrade_another_process_finished_does_not_wait_for_running_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SQLiteStore(tmp_path / "wonka.db")
    store.save_baseline(SLUG, "abc")
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with SQLiteStore(tmp_path / "wonka.db").hold(ISSUE):
            holding.set()
            release.wait(_TIMEOUT_SECONDS)

    holder = threading.Thread(target=hold)
    holder.start()
    assert holding.wait(_TIMEOUT_SECONDS)
    reads = iter([None])
    stored = schema._stored_revision
    # This process read the revision before another one upgraded the database.
    monkeypatch.setattr(
        schema, "_stored_revision", lambda connection: next(reads, stored(connection))
    )
    upgrade = threading.Thread(
        target=schema.migrate, args=(store.path, tmp_path / "locks", lambda: False)
    )
    upgrade.start()
    upgrade.join(_WAIT_SECONDS * 4)
    finished = not upgrade.is_alive()
    release.set()
    holder.join(_TIMEOUT_SECONDS)
    upgrade.join(_TIMEOUT_SECONDS)

    assert finished, "the upgrade waited for a running step with nothing to do"

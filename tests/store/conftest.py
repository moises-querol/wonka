from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command

from wonka.store import Store, schema
from wonka.store.sqlite import SQLiteStore

# Every implementation of `Store`, each making a new, empty store in a folder.
# The store tests run unchanged against each.
IMPLEMENTATIONS: dict[str, Callable[[Path], Store]] = {
    "sqlite": lambda folder: SQLiteStore(folder / "wonka.db"),
}


@pytest.fixture(params=sorted(IMPLEMENTATIONS))
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Store:
    return IMPLEMENTATIONS[request.param](tmp_path / "store")


def _move(path: Path, revision: str, *, up: bool) -> None:
    database = schema.engine(f"sqlite:///{path}")
    try:
        with database.begin() as connection:
            config = schema._config(schema.VERSION_LOCATIONS)
            config.attributes["connection"] = connection
            (command.upgrade if up else command.downgrade)(config, revision)
    finally:
        database.dispose()


@pytest.fixture
def database_at() -> Callable[[Path, str], None]:
    """Upgrade the database at a path to a revision, short of the head.

    A test of a revision builds a populated database at the revision before
    it with this, then lets a store upgrade it.
    """
    return lambda path, revision: _move(path, revision, up=True)


@pytest.fixture
def database_down_to() -> Callable[[Path, str], None]:
    """Downgrade the database at a path to a revision, or to `base`."""
    return lambda path, revision: _move(path, revision, up=False)


def _items(body: str) -> list[str]:
    """The comma-separated items of a CREATE TABLE's body, outside parentheses."""
    items, depth, start = [], 0, 0
    for at, character in enumerate(body):
        depth += {"(": 1, ")": -1}.get(character, 0)
        if character == "," and depth == 0:
            items.append(body[start:at])
            start = at + 1
    items.append(body[start:])
    return [" ".join(item.split()) for item in items]


_CONSTRAINT = re.compile(r"(CONSTRAINT|PRIMARY KEY|UNIQUE|CHECK|FOREIGN KEY)\b")


def normalized_schema(path: Path) -> dict[str, object]:
    """The database's tables and indexes, however their SQL was spaced or ordered.

    A table is its columns in order and its constraints as a set, since a
    table a batch operation copied renders its constraints in another order.
    `alembic_version` is left out.
    """
    with closing(sqlite3.connect(path)) as connection:
        rows = connection.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL "
            "AND name != 'alembic_version'"
        ).fetchall()
    found: dict[str, object] = {}
    for kind, name, sql in rows:
        sql = str(sql).replace('"', "")
        if kind != "table":
            found[f"{kind} {name}"] = " ".join(sql.split())
            continue
        items = _items(sql[sql.index("(") + 1 : sql.rindex(")")])
        found[f"table {name}"] = (
            [item for item in items if not _CONSTRAINT.match(item)],
            frozenset(item for item in items if _CONSTRAINT.match(item)),
        )
    return found


@pytest.fixture
def schema_of() -> Callable[[Path], dict[str, object]]:
    """`normalized_schema`, for tests that compare two databases' schemas."""
    return normalized_schema

"""Run the store's schema revisions, as Alembic loads this file to do.

Wonka's store passes the connection to upgrade in `config.attributes`, inside
the one transaction it began, which every pending revision then shares. The
`alembic` command instead connects to the URL given with `-x url=...`, or to
`sqlalchemy.url` in `alembic.ini`, and runs them in one transaction of its own.

Autogenerate and `alembic check` compare the database with `tables.metadata`.
SQLite alters most of a table only by copying it, so revisions use batch
operations, and foreign keys are checked once, after the last step.
"""

from __future__ import annotations

from alembic import context
from sqlalchemy import Connection

# Imported for its side effect: copies by batch operations leave generated
# columns to SQLite.
import wonka.store.batch  # noqa: F401
from wonka.store import tables
from wonka.store.schema import check_foreign_keys, engine

config = context.config


def _url() -> str:
    url = context.get_x_argument(as_dictionary=True).get("url")
    url = url or config.get_main_option("sqlalchemy.url")
    if not url:
        raise ValueError(
            "No database to migrate: pass -x url=sqlite:///<path>, or set "
            "sqlalchemy.url in alembic.ini."
        )
    return url


def _run(connection: Connection) -> None:
    context.configure(
        connection=connection,
        # The engine begins each transaction itself, so SQLite's DDL is
        # transactional, and all pending revisions share one: a revision that
        # fails leaves the database as it was.
        transactional_ddl=True,
        transaction_per_migration=False,
        on_version_apply=config.attributes.get("on_version_apply"),
        target_metadata=tables.metadata,
        render_as_batch=True,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        context.run_migrations()
        check_foreign_keys(connection)


def _online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    database = engine(_url())
    try:
        with database.connect() as connection:
            _run(connection)
    finally:
        database.dispose()


def _offline() -> None:
    context.configure(
        url=_url(),
        literal_binds=True,
        transactional_ddl=True,
        target_metadata=tables.metadata,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    _offline()
else:
    _online()

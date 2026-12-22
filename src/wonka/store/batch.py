"""Alembic's SQLite implementation, made to copy tables with generated columns.

A batch operation alters a SQLite table by copying it to a new one, and
Alembic's copy inserts into every column, which SQLite refuses for a
generated one, such as those `issues` read from its log until revision
0016. Importing this
module puts this implementation in the place of Alembic's for SQLite, as
`migrations/env.py` does, so a copy leaves generated columns to SQLite.
"""

from __future__ import annotations

from alembic.ddl.sqlite import SQLiteImpl
from alembic.operations.batch import ApplyBatchImpl
from sqlalchemy import Table


class GeneratedColumnsImpl(SQLiteImpl):
    """SQLite's implementation, whose batch copies skip generated columns."""

    # Naming the dialect registers the class as Alembic's implementation of it.
    __dialect__ = "sqlite"

    def prep_table_for_batch(self, batch_impl: ApplyBatchImpl, table: Table) -> None:
        super().prep_table_for_batch(batch_impl, table)
        for column in table.c:
            if column.computed is not None:
                batch_impl.column_transfers.get(column.name, {}).pop("expr", None)

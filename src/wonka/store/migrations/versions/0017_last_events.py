"""Keep the last pass and clean-up times in the rows of one `last_events`.

`last_pass` and `last_clean` named their time `finished_at`, though
`last_clean` holds when the clean-up started; `last_events` names it `at`.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

# A frozen copy of the kinds `wonka.store.event_rows` names, each with the
# table that kept it before this revision: a shipped revision never changes.
_TABLES = {"pass": "last_pass", "clean": "last_clean"}
_ONLY_ROW = 1
# The table names come from `_TABLES`, never from input.
_UP = "INSERT INTO last_events (kind, at) SELECT :kind, finished_at FROM {table}"
_DOWN = (
    "INSERT INTO {table} (id, finished_at) SELECT :id, at FROM last_events "
    "WHERE kind = :kind"
)


def upgrade() -> None:
    kinds = ", ".join(f"'{kind}'" for kind in _TABLES)
    op.create_table(
        "last_events",
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("at", sa.Text(), nullable=False),
        sa.CheckConstraint(f"kind IN ({kinds})", name=op.f("ck_last_events_kind")),
        sa.PrimaryKeyConstraint("kind", name=op.f("pk_last_events")),
    )
    for kind, table in _TABLES.items():
        op.execute(sa.text(_UP.format(table=table)).bindparams(kind=kind))
        op.drop_table(table)


def downgrade() -> None:
    for kind, table in _TABLES.items():
        op.create_table(
            table,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("finished_at", sa.Text(), nullable=False),
            sa.CheckConstraint("id = 1", name=op.f(f"ck_{table}_id")),
            sa.PrimaryKeyConstraint("id", name=op.f(f"pk_{table}")),
        )
        op.execute(
            sa.text(_DOWN.format(table=table)).bindparams(id=_ONLY_ROW, kind=kind)
        )
    op.drop_table("last_events")

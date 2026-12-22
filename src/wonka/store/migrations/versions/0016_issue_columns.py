"""Keep each field of an issue's log in a column of `issues`, not in `log`.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-22
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

# A frozen copy of the first version of `wonka.store.issue_columns`: a
# shipped revision never changes, so it does not follow that module.
_Field = tuple[str, str, type]
_VALUES: tuple[_Field, ...] = (
    ("repository", "code_repository", str),
    ("status", "status", str),
    ("branch", "branch", str),
    ("base", "base", str),
    ("base_reported", "base_reported", str),
    ("plan_sha256", "plan_sha256", str),
    ("issue_sha256", "issue_sha256", str),
    ("head_commit", "head_commit", str),
    ("ci_reviewed_commit", "ci_reviewed_commit", str),
    ("draft_state", "draft_state", str),
    ("draft_pending", "draft_pending", str),
    ("squashed", "squashed", bool),
    ("merge_refused", "merge_refused", bool),
    ("bot_runs", "bot_runs", int),
    ("bot_stop", "bot_stop", str),
    ("status_comment_id", "status_comment_id", int),
    ("retry_after_run", "retry_after_run", int),
    ("cancelled", "cancelled", bool),
    ("notice", "notice", str),
    ("issue_closed", "issue_closed", bool),
    ("history_recorded", "history_recorded", bool),
    ("closed_as_done", "closed_as_done", str),
    ("fresh_branch", "fresh_branch", bool),
    ("repository_file_reported", "repository_file_reported", str),
)
_OBJECTS: tuple[tuple[str, tuple[_Field, ...]], ...] = (
    (
        "issue",
        (
            ("number", "issue_number", int),
            ("url", "issue_url", str),
            ("title", "title", str),
        ),
    ),
    (
        "pull_request",
        (("number", "pull_request", int), ("url", "pull_request_url", str)),
    ),
    (
        "waiting",
        (
            ("situation", "waiting", str),
            ("phase", "waiting_phase", str),
            ("next_step", "waiting_next_step", str),
            ("since", "waiting_since", str),
        ),
    ),
    (
        "last_step",
        (
            ("step", "last_step", str),
            ("started_at", "last_step_started_at", str),
            ("finished_at", "last_step_finished_at", str),
            ("error", "last_step_error", str),
        ),
    ),
    (
        "reviewed",
        (("tree", "reviewed_tree", str), ("plan_sha256", "reviewed_plan_sha256", str)),
    ),
    ("measured", (("commit", "measured_commit", str), ("size", "measured_size", str))),
)
_DOCUMENTS = (
    "candidates",
    "criteria",
    "criteria_conflicts",
    "addressed_comments",
    "commands",
    "reacted_mentions",
    "planning",
    "status_labels",
    "settings",
    "merge_queue",
    "merged",
    "merged_lessons",
    "dependencies",
    "decisions",
    "superseded_work",
)
_COLUMNS: tuple[str, ...] = (
    *(column for _, column, _ in _VALUES),
    *(column for _, keys in _OBJECTS for _, column, _ in keys),
    *_DOCUMENTS,
)
_TYPES: dict[str, type] = {
    column: kind
    for _, column, kind in (*_VALUES, *(key for _, keys in _OBJECTS for key in keys))
}
# The fields the schema revision replaces, or only old logs have.
_DROPPED = frozenset(("version", "read_check", "budget_counted"))
_KNOWN = frozenset(
    (
        "updated_at",
        *(field for field, _, _ in _VALUES),
        *(field for field, _ in _OBJECTS),
        *_DOCUMENTS,
    )
)
# The log version every log had, which revision 0015 reads.
_LOG_VERSION = 1
# The row's own columns, which both shapes of the table keep as they are.
_ROW = (
    "id",
    "repository_id",
    "number",
    "parent_id",
    "created_at",
    "updated_at",
    "finished_at",
    "plan",
)
# The columns revision 0015 computes from the log: name, type, path, stored.
_COMPUTED = (
    ("title", sa.Text(), "$.issue.title", True),
    ("status", sa.Text(), "$.status", True),
    ("branch", sa.Text(), "$.branch", False),
    ("pull_request", sa.Integer(), "$.pull_request.number", True),
    ("waiting", sa.Text(), "$.waiting.situation", True),
    ("waiting_phase", sa.Text(), "$.waiting.phase", False),
    ("waiting_next_step", sa.Text(), "$.waiting.next_step", False),
    ("waiting_since", sa.Text(), "$.waiting.since", False),
    ("issue_url", sa.Text(), "$.issue.url", False),
    ("pull_request_url", sa.Text(), "$.pull_request.url", False),
    ("log_version", sa.Integer(), "$.version", False),
)
# The indexes of `issues`: name, columns, and condition, in which `{stored}`
# is the condition of a row that holds a log or a plan.
_INDEXES = (
    (
        "issues_by_finished",
        ["finished_at", "repository_id", "status"],
        "finished_at IS NOT NULL AND ({stored})",
    ),
    ("issues_by_parent", ["parent_id"], "parent_id IS NOT NULL"),
    (
        "issues_summarized",
        [
            "updated_at",
            "repository_id",
            "status",
            "finished_at",
            "waiting",
            "pull_request",
            "number",
            "created_at",
            "title",
        ],
        "{stored}",
    ),
    ("issues_by_repository", ["repository_id", "updated_at"], "{stored}"),
    (
        "issues_unfinished",
        [
            "repository_id",
            "status",
            "waiting",
            "pull_request",
            "updated_at",
            "finished_at",
            "title",
        ],
        "finished_at IS NULL AND ({stored})",
    ),
)
_NAMED = "repositories.owner || '/' || repositories.name || '#' || issues.number"
_COPY = "_issues_copy"


def _checked(name: str, field: str, value: object, kind: type) -> object:
    if value is None:
        return None
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ValueError(
            f"The {field} in the log of {name} is a {type(value).__name__}, "
            f"not a {kind.__name__}."
        )
    return value


def _split(name: str, log: Mapping[str, object]) -> tuple[list[object], object]:
    """A log's values in `_COLUMNS` order and its `updated_at`, naming the
    issue and field that cannot move."""
    unknown = sorted(set(log) - _KNOWN - _DROPPED)
    if unknown:
        raise ValueError(
            f"The log of {name} has fields no column keeps: {', '.join(unknown)}."
        )
    if log.get("status") is None:
        raise ValueError(f"The log of {name} has no status.")
    values: list[object] = [
        _checked(name, field, log.get(field), kind) for field, _, kind in _VALUES
    ]
    for field, keys in _OBJECTS:
        found = log.get(field) or {}
        if not isinstance(found, Mapping):
            raise ValueError(
                f"The {field} in the log of {name} is a {type(found).__name__}, "
                "not an object."
            )
        extra = sorted(set(found) - {key for key, _, _ in keys})
        if extra:
            raise ValueError(
                f"The {field} in the log of {name} has keys no column keeps: "
                f"{', '.join(extra)}."
            )
        values.extend(
            _checked(name, f"{field}.{key}", found.get(key), kind)
            for key, _, kind in keys
        )
    values.extend(
        None if log.get(field) is None else json.dumps(log.get(field))
        for field in _DOCUMENTS
    )
    return values, _checked(name, "updated_at", log.get("updated_at"), str)


def _join(values: Sequence[object], updated_at: object) -> dict[str, object]:
    """The log of a row's values in `_COLUMNS` order, as revision 0015 kept it."""
    by_column = dict(zip(_COLUMNS, values, strict=True))

    def read(column: str) -> object:
        value = by_column[column]
        return bool(value) if value is not None and _TYPES[column] is bool else value

    log: dict[str, object] = {"version": _LOG_VERSION}
    for field, column, _ in _VALUES:
        if (value := read(column)) is not None:
            log[field] = value
    for field, keys in _OBJECTS:
        found = {key: read(column) for key, column, _ in keys}
        if any(value is not None for value in found.values()):
            log[field] = {
                key: value for key, value in found.items() if value is not None
            }
    log["updated_at"] = updated_at
    for field in _DOCUMENTS:
        if (text := by_column[field]) is not None:
            log[field] = json.loads(str(text))
    return log


def _column(name: str) -> sa.Column[object]:
    kind = _TYPES.get(name)
    return sa.Column(
        name,
        {int: sa.Integer(), bool: sa.Boolean()}.get(kind, sa.Text()),
        nullable=True,
    )


def _row_columns() -> list[sa.Column[object]]:
    """The row's own columns but `plan`, which comes last in either shape."""
    return [
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("parent_id", sa.Integer(), nullable=True),
    ]


def _constraints() -> list[sa.Constraint]:
    """The constraints of `issues`, named as the table's own though they are
    made on the copy that takes its place."""
    return [
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["issues.id"],
            name="fk_issues_parent_id_issues",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name="fk_issues_repository_id_repositories",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_issues"),
        sa.UniqueConstraint(
            "repository_id", "number", name="uq_issues_repository_id_number"
        ),
    ]


def _replace(columns: list[sa.Column[object]], rows: list[dict[str, object]]) -> None:
    """Put a copy of `issues` with `columns` and `rows` in the table's place.

    `ALTER TABLE` adds a column only at the end, so the table is copied
    whole. The other tables' foreign keys name `issues`, which is the copy
    once it is renamed; the store's engine checks them all before it commits.
    """
    for name, _, _ in _INDEXES:
        op.drop_index(name, table_name="issues")
    copy = op.create_table(_COPY, *columns, *_constraints())
    if rows:
        op.bulk_insert(copy, rows)
    op.drop_table("issues")
    op.rename_table(_COPY, "issues")


def _indexes(stored: str) -> None:
    for name, columns, condition in _INDEXES:
        op.create_index(
            name,
            "issues",
            columns,
            sqlite_where=sa.text(condition.format(stored=stored)),
        )


def upgrade() -> None:
    bind = op.get_bind()
    # Every log is checked before anything moves, so a bad one fails the
    # revision with its issue named and the database at 0015.
    rows = []
    for row in bind.execute(
        sa.text(
            f"SELECT {', '.join(f'issues.{c}' for c in _ROW)}, {_NAMED}, "  # noqa: S608
            "issues.log FROM issues "
            "JOIN repositories ON repositories.id = issues.repository_id "
            "ORDER BY issues.id"
        )
    ).fetchall():
        kept = dict(zip(_ROW, row, strict=False))
        name, text = row[len(_ROW)], row[len(_ROW) + 1]
        values: list[object] = [None] * len(_COLUMNS)
        if text is not None:
            log = json.loads(text)
            if not isinstance(log, dict):
                raise ValueError(f"The log of {name} is no object.")
            values, updated_at = _split(name, log)
            # The row followed the log at every save of it, and the plan's
            # saves since; a log saved before that keeps its own time.
            kept["updated_at"] = updated_at or kept["updated_at"]
        rows.append(kept | dict(zip(_COLUMNS, values, strict=True)))
    _replace(
        [
            *_row_columns(),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
            sa.Column("finished_at", sa.Text(), nullable=True),
            *(_column(name) for name in _COLUMNS),
            sa.Column("plan", sa.Text(), nullable=True),
        ],
        rows,
    )
    _indexes("status IS NOT NULL OR plan IS NOT NULL")


def downgrade() -> None:
    """Put each row's columns back into its log, with the log version 0015
    reads, and compute the columns 0015 computes from it again."""
    bind = op.get_bind()
    rows = []
    for row in bind.execute(
        sa.text(
            f"SELECT {', '.join(_ROW)}, {', '.join(_COLUMNS)} "  # noqa: S608
            "FROM issues ORDER BY id"
        )
    ).fetchall():
        kept = dict(zip(_ROW, row, strict=False))
        values = row[len(_ROW) :]
        status = values[_COLUMNS.index("status")]
        log = None if status is None else json.dumps(_join(values, kept["updated_at"]))
        rows.append(kept | {"log": log})
    _replace(
        [
            *_row_columns(),
            sa.Column("log", sa.Text(), nullable=True),
            sa.Column("plan", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("updated_at", sa.Text(), nullable=False),
            sa.Column("finished_at", sa.Text(), nullable=True),
            *(
                sa.Column(
                    name,
                    kind,
                    sa.Computed(f"json_extract(log, '{path}')", persisted=stored),
                    nullable=True,
                )
                for name, kind, path, stored in _COMPUTED
            ),
        ],
        rows,
    )
    _indexes("log IS NOT NULL OR plan IS NOT NULL")

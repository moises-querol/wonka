"""The fields of an issue's log, which the SQLite store keeps in columns of `issues`.

The store splits a log into its columns when it saves it and joins them back
when it reads it, so callers see one log, as `runs` does for a log's runs. A
field of one value has a typed column of its own, such as `status`; a small
object has one column per value, such as `last_step` and `last_step_error`;
a list or a larger document is JSON in a column of its own, such as
`criteria`. `updated_at` is the row's own column, and the runs and code
steps have tables of their own.

Null is no value: a field or an object's key that is null, or an object all
of whose values are, reads back left out. Every log has a `status`, so a row
whose `status` is NULL holds no log.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

# A key of a log or of one of its objects, the column that keeps its value,
# and the type of that value.
Field = tuple[str, str, type]
# Fields of one value, in the table's order.
VALUES: tuple[Field, ...] = (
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
# Small objects, one column per value, in the table's order.
OBJECTS: tuple[tuple[str, tuple[Field, ...]], ...] = (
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
# Fields kept as JSON, each in a column of the same name, in the table's order.
DOCUMENTS = (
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
    "checks_not_reported",
)
# The log's field the row's own `updated_at` keeps.
UPDATED_AT = "updated_at"
# Every column a log is kept in but `updated_at`, in the table's order: the
# typed ones first, so a read of them skips no JSON.
COLUMNS: tuple[str, ...] = (
    *(column for _, column, _ in VALUES),
    *(column for _, keys in OBJECTS for _, column, _ in keys),
    *DOCUMENTS,
)
# The type of each typed column's value; the others hold JSON text.
TYPES: dict[str, type] = {
    column: kind
    for _, column, kind in (*VALUES, *(key for _, keys in OBJECTS for key in keys))
}
# Rows that hold a log or a plan, as every query of issues with state says it.
STORED = "(issues.status IS NOT NULL OR issues.plan IS NOT NULL)"
_KNOWN = frozenset(
    (
        UPDATED_AT,
        *(field for field, _, _ in VALUES),
        *(o for o, _ in OBJECTS),
        *DOCUMENTS,
    )
)


def _checked(name: str, field: str, value: object, kind: type) -> object:
    """`value`, unless it is of another type than `kind`; None stays None."""
    if value is None:
        return None
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ValueError(
            f"The {field} in the log of {name} is a {type(value).__name__}, "
            f"not a {kind.__name__}."
        )
    return value


def split(name: str, log: Mapping[str, object]) -> tuple[list[object], str | None]:
    """The values of a log without its runs, in `COLUMNS` order, and its
    `updated_at`.

    `name` is the issue as `owner/repository#N`, which an error names, as it
    does a field of no column or of the wrong type, and a log with no status.
    """
    unknown = sorted(set(log) - _KNOWN)
    if unknown:
        raise ValueError(
            f"The log of {name} has fields no column keeps: {', '.join(unknown)}."
        )
    if log.get("status") is None:
        raise ValueError(f"The log of {name} has no status.")
    values: list[object] = [
        _checked(name, field, log.get(field), kind) for field, _, kind in VALUES
    ]
    for field, keys in OBJECTS:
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
        for field in DOCUMENTS
    )
    updated_at = _checked(name, UPDATED_AT, log.get(UPDATED_AT), str)
    return values, None if updated_at is None else str(updated_at)


def join(values: Sequence[object], updated_at: str) -> dict[str, object]:
    """The log whose values `split` gave, in `COLUMNS` order, without its runs."""
    by_column = dict(zip(COLUMNS, values, strict=True))

    def read(column: str) -> object:
        value = by_column[column]
        return bool(value) if value is not None and TYPES[column] is bool else value

    log: dict[str, object] = {}
    for field, column, _ in VALUES:
        if (value := read(column)) is not None:
            log[field] = value
    for field, keys in OBJECTS:
        found = {key: read(column) for key, column, _ in keys}
        if any(value is not None for value in found.values()):
            log[field] = {
                key: value for key, value in found.items() if value is not None
            }
    log[UPDATED_AT] = updated_at
    for field in DOCUMENTS:
        if (text := by_column[field]) is not None:
            log[field] = json.loads(str(text))
    return log

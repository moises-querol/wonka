"""The store's schema as it is at the head revision, declared for Alembic.

Alembic compares these tables with a database to autogenerate a revision and
to check that the revisions build exactly this schema. Nothing queries
through them: the store's queries stay `sqlite3`. Types stay portable: ids
and counts are INTEGER, flags BOOLEAN, and texts, JSON, and ISO 8601 UTC
times TEXT.

A change to the schema changes this module first, then adds a revision that
takes a database there. Every revision ships a `downgrade()` that restores the
schema before it, keeping the data that schema can hold.
"""

from __future__ import annotations

import sqlalchemy as sa

from wonka.store import issue_columns

# Names every constraint, so a revision can drop or alter it by name and
# autogenerate renders the same names each time.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
metadata = sa.MetaData(naming_convention=NAMING_CONVENTION)


def _column(name: str) -> sa.Column[object]:
    """The column of `issues` that keeps one field, or one value of an object,
    of an issue's log, typed as `issue_columns` types it; JSON is TEXT."""
    kind = issue_columns.TYPES.get(name)
    return sa.Column(name, {int: sa.Integer, bool: sa.Boolean}.get(kind, sa.Text))


repositories = sa.Table(
    "repositories",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("host", sa.Text, nullable=False),
    sa.Column("owner", sa.Text, nullable=False),
    sa.Column("name", sa.Text, nullable=False),
    # Its index also serves lookups by host and owner alone.
    sa.UniqueConstraint("host", "owner", "name"),
)

# An issue row without a log or plan is a marker that keeps the issue a
# lesson names, or the parent of such an issue. Each field of a log has a
# column, as `issue_columns` says: those of one value first, then JSON ones,
# then the plan, so a summary reads its columns without skipping any JSON.
# A row holds a log when its `status` is not NULL.
_STORED = "status IS NOT NULL OR plan IS NOT NULL"
issues = sa.Table(
    "issues",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column(
        "repository_id", sa.Integer, sa.ForeignKey("repositories.id"), nullable=False
    ),
    sa.Column("number", sa.Integer, nullable=False),
    sa.Column("parent_id", sa.Integer, sa.ForeignKey("issues.id", ondelete="CASCADE")),
    sa.Column("created_at", sa.Text, nullable=False),
    # The log's `updated_at`, or when the plan was last saved if that was later.
    sa.Column("updated_at", sa.Text, nullable=False),
    sa.Column("finished_at", sa.Text),
    *(_column(name) for name in issue_columns.COLUMNS),
    # The plan as JSON sections; `wonka/plan/document.py` describes it.
    sa.Column("plan", sa.Text),
    sa.UniqueConstraint("repository_id", "number"),
    # The issues with a log or plan that finished, by when, so a count of
    # those finished since a moment reads only them.
    sa.Index(
        "issues_by_finished",
        "finished_at",
        "repository_id",
        "status",
        sqlite_where=sa.text(f"finished_at IS NOT NULL AND ({_STORED})"),
    ),
    sa.Index(
        "issues_by_parent", "parent_id", sqlite_where=sa.text("parent_id IS NOT NULL")
    ),
    # Every column an issue summary filters or sorts by, for the issues with
    # a log or plan, so a page scans this index and reads only its shown rows.
    # Newest first is the summaries' usual order.
    sa.Index(
        "issues_summarized",
        "updated_at",
        "repository_id",
        "status",
        "finished_at",
        "waiting",
        "pull_request",
        "number",
        "created_at",
        "title",
        sqlite_where=sa.text(_STORED),
    ),
    # How many issues with a log or plan each repository has, and its last
    # save, read in the repository's order with no other column.
    sa.Index(
        "issues_by_repository",
        "repository_id",
        "updated_at",
        sqlite_where=sa.text(_STORED),
    ),
    # The few unfinished issues with every column a count of them reads, so
    # counting them skips the finished ones that are most of the table.
    sa.Index(
        "issues_unfinished",
        "repository_id",
        "status",
        "waiting",
        "pull_request",
        "updated_at",
        "finished_at",
        "title",
        sqlite_where=sa.text(f"finished_at IS NULL AND ({_STORED})"),
    ),
)

# Each run of an issue's log, which `issues` does not hold. `body` is
# the run's JSON without the keys its columns hold, so no fact is kept twice.
# Its unique index also serves reading an issue's runs in order.
runs = sa.Table(
    "runs",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column(
        "issue_id",
        sa.Integer,
        sa.ForeignKey("issues.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("run", sa.Integer, nullable=False),
    sa.Column("trigger", sa.Text),
    sa.Column("started_at", sa.Text),
    sa.Column("finished_at", sa.Text),
    sa.Column("outcome", sa.Text),
    sa.Column("body", sa.Text, nullable=False),
    sa.UniqueConstraint("issue_id", "run"),
)

# Each process that ran an issue's clone's code, saved as it starts and again
# as it ends: `run_id` is the run under way, NULL for one outside any run,
# such as an install or the baseline tests. `command` is a JSON list. No
# load or save of the issue's log reads or writes these rows; the indexes let
# deleting an issue or a run find its rows without a scan.
code_steps = sa.Table(
    "code_steps",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column(
        "issue_id",
        sa.Integer,
        sa.ForeignKey("issues.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("run_id", sa.Integer, sa.ForeignKey("runs.id", ondelete="CASCADE")),
    sa.Column("step", sa.Text, nullable=False),
    sa.Column("command", sa.Text, nullable=False),
    sa.Column("image", sa.Text, nullable=False),
    sa.Column("exit_code", sa.Integer),
    sa.Column("timed_out", sa.Boolean, nullable=False),
    sa.Column("output_tail", sa.Text, nullable=False),
    sa.Column("error", sa.Text),
    sa.Column("started_at", sa.Text),
    sa.Column("finished_at", sa.Text),
    sa.Index("code_steps_by_issue", "issue_id"),
    sa.Index("code_steps_by_run", "run_id"),
)

# What Wonka last learned of an issue's pull request `number`: its checks,
# review, and mergeability, each with when it was learned, and `learned_at`,
# the last of those. A row of another number than the issue's pull request is
# stale and reads as none.
pull_requests = sa.Table(
    "pull_requests",
    metadata,
    sa.Column(
        "issue_id",
        sa.Integer,
        sa.ForeignKey("issues.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    sa.Column("number", sa.Integer, nullable=False),
    sa.Column("checks", sa.Text),
    sa.Column("checks_at", sa.Text),
    sa.Column("review", sa.Text),
    sa.Column("review_at", sa.Text),
    sa.Column("mergeable", sa.Text),
    sa.Column("mergeable_at", sa.Text),
    sa.Column("learned_at", sa.Text, nullable=False),
    sa.CheckConstraint("checks IN ('passing', 'failing', 'pending')", name="checks"),
    sa.CheckConstraint(
        "review IN ('approved', 'changes_requested', 'none')", name="review"
    ),
    sa.CheckConstraint(
        "mergeable IN ('clean', 'conflict', 'unknown')", name="mergeable"
    ),
    # Finds the pull requests learned of since a poll's last answer.
    sa.Index("pull_requests_by_learned", "learned_at"),
)

# `lesson` is the rule alone; its source is in the other columns. A source
# issue has no ON DELETE action, so a delete that would orphan it fails.
lessons = sa.Table(
    "lessons",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column(
        "repository_id", sa.Integer, sa.ForeignKey("repositories.id"), nullable=False
    ),
    sa.Column("kind", sa.Text, nullable=False),
    sa.Column("status", sa.Text, nullable=False, server_default="active"),
    sa.Column("origin", sa.Text, nullable=False),
    sa.Column("position", sa.Integer, nullable=False),
    sa.Column("lesson", sa.Text, nullable=False),
    sa.Column("source_issue_id", sa.Integer, sa.ForeignKey("issues.id")),
    sa.Column("source_url", sa.Text),
    sa.Column("created_at", sa.Text, nullable=False),
    sa.Column("updated_at", sa.Text, nullable=False),
    sa.CheckConstraint("kind IN ('implement', 'review')", name="kind"),
    sa.CheckConstraint("status IN ('active', 'archived', 'disabled')", name="status"),
    sa.CheckConstraint("origin IN ('learned', 'compiled', 'person')", name="origin"),
    sa.CheckConstraint(
        "(origin = 'learned') = (source_issue_id IS NOT NULL)", name="source"
    ),
    sa.Index("lessons_of_repository", "repository_id", "kind", "status", "position"),
    # Finds the lessons an issue is the source of, as forgetting an issue and
    # the foreign key check of deleting one do.
    sa.Index(
        "lessons_by_source",
        "source_issue_id",
        sqlite_where=sa.text("source_issue_id IS NOT NULL"),
    ),
)

baselines = sa.Table(
    "baselines",
    metadata,
    sa.Column(
        "repository_id", sa.Integer, sa.ForeignKey("repositories.id"), primary_key=True
    ),
    sa.Column("tree", sa.Text, nullable=False),
    sa.Column("updated_at", sa.Text, nullable=False),
)

# What model calls used, per UTC hour. Derived from the logs as they are
# written, so it outlives them. It names its issue by repository and number, not
# by an `issues` row; `repository_id` is the repository the issue changes.
_USAGE_COUNTS = (
    "requests",
    "failed",
    "input",
    "output",
    "reasoning",
    "cache_read",
    "cache_write",
)
usage = sa.Table(
    "usage",
    metadata,
    sa.Column(
        "issue_repository_id",
        sa.Integer,
        sa.ForeignKey("repositories.id"),
        primary_key=True,
    ),
    sa.Column("number", sa.Integer, primary_key=True),
    sa.Column("hour", sa.Text, primary_key=True),
    sa.Column("role", sa.Text, primary_key=True),
    sa.Column("model", sa.Text, primary_key=True),
    sa.Column("effort", sa.Text, primary_key=True),
    sa.Column(
        "repository_id", sa.Integer, sa.ForeignKey("repositories.id"), nullable=False
    ),
    sa.Column("seconds", sa.Float, nullable=False),
    *(sa.Column(name, sa.Integer, nullable=False) for name in _USAGE_COUNTS),
    sa.CheckConstraint(
        " AND ".join(f"{name} >= 0" for name in ("seconds", *_USAGE_COUNTS)),
        name="counts",
    ),
    sa.Index("usage_by_repository", "repository_id", "hour"),
)

outages = sa.Table(
    "outages",
    metadata,
    sa.Column("model", sa.Text, primary_key=True),
    sa.Column("reason", sa.Text, nullable=False),
    sa.Column("detail", sa.Text),
    sa.Column("since", sa.Text, nullable=False),
    sa.CheckConstraint(
        "reason IN ('out_of_credit', 'unavailable', 'rate_limited', 'unauthorized')",
        name="reason",
    ),
)

# Digests, with a space between them, of the messages a `work` pass last printed
# on each subject: an issue's URL, a repository at its daily token budget, or
# the pass itself.
messages = sa.Table(
    "messages",
    metadata,
    sa.Column("subject", sa.Text, primary_key=True),
    sa.Column("digest", sa.Text, nullable=False),
)

# When the last `work` pass finished, in the only row.
last_pass = sa.Table(
    "last_pass",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("finished_at", sa.Text, nullable=False),
    sa.CheckConstraint("id = 1", name="id"),
)

# When the last clean-up finished, by `wonka clean` or a `work` pass, in the
# only row.
last_clean = sa.Table(
    "last_clean",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("finished_at", sa.Text, nullable=False),
    sa.CheckConstraint("id = 1", name="id"),
)

# One row per finished issue and model: derived data `status --history` reads,
# which the logs and GitHub can rebuild. It names its issue by number, not by
# an `issues` row, so it outlives the issue's log and plan. `toolchains` is a
# comma-separated, sorted list; the issue-wide columns repeat on each model's
# row.
history = sa.Table(
    "history",
    metadata,
    sa.Column(
        "repository_id", sa.Integer, sa.ForeignKey("repositories.id"), primary_key=True
    ),
    sa.Column("number", sa.Integer, primary_key=True),
    sa.Column("model", sa.Text, primary_key=True),
    sa.Column("tokens", sa.Integer, nullable=False),
    sa.Column("outcome", sa.Text, nullable=False),
    sa.Column("planned_size", sa.Text),
    sa.Column("measured_size", sa.Text),
    sa.Column("toolchains", sa.Text, nullable=False),
    sa.Column("runs", sa.Integer, nullable=False),
    sa.Column("working_seconds", sa.Integer, nullable=False),
    sa.Column("review_rounds", sa.Integer, nullable=False),
    sa.Column("pull_request", sa.Integer),
    sa.Column("issue_opened_at", sa.Text),
    sa.Column("started_at", sa.Text),
    sa.Column("pull_request_opened_at", sa.Text),
    sa.Column("ended_at", sa.Text),
    sa.Column("recorded_at", sa.Text, nullable=False),
    sa.CheckConstraint("outcome IN ('merged', 'closed')", name="outcome"),
    sa.CheckConstraint(
        "tokens >= 0 AND runs >= 0 AND working_seconds >= 0 AND review_rounds >= 0",
        name="counts",
    ),
    # A key's newest merged rows are read through these: a repository's
    # through the first, an owner's through the second, each already in
    # `ended_at` order so the read stops at its limit.
    # Only merged rows: a key whose rows all closed then reads none.
    sa.Index(
        "history_by_repository",
        "repository_id",
        "model",
        "planned_size",
        "ended_at",
        sqlite_where=sa.text("outcome = 'merged'"),
    ),
    sa.Index(
        "history_by_model",
        "model",
        "planned_size",
        "ended_at",
        sqlite_where=sa.text("outcome = 'merged'"),
    ),
)

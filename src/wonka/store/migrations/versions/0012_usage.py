"""Keep what model calls used per hour, in place of a total per day.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-19
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

# A frozen copy of the first version of `wonka.workspace.usage`: a shipped
# revision never changes, so it does not follow that module. Requests had no
# time of their own yet, so an entry counts whole in the hour it started.
_ROLES = {"planning": "plan", "rounds": "implement"}
_COUNTS = (
    "requests",
    "failed",
    "input",
    "output",
    "reasoning",
    "cache_read",
    "cache_write",
)
_CACHE_WRITES = (
    "cache_creation",
    "ephemeral_5m_input_tokens",
    "ephemeral_1h_input_tokens",
)
_KEY = ("hour", "role", "model", "effort")


def _entries(
    value: object, name: str, started: str | None
) -> Iterator[tuple[str, str, dict[str, object]]]:
    if isinstance(value, list):
        for item in value:
            yield from _entries(item, name, started)
    if not isinstance(value, dict):
        return
    started = value.get("started_at") or started
    if isinstance(value.get("usage"), dict) and value.get("model") and started:
        yield str(value.get("purpose") or _ROLES.get(name, name)), started, value
    for key, item in value.items():
        yield from _entries(item, key, started)


def _tokens(usage: object) -> Counter[str]:
    if not isinstance(usage, dict):
        return Counter()
    if "input_tokens" not in usage:
        return sum((_tokens(item) for item in usage.values()), Counter())
    details = usage.get("input_token_details") or {}
    read = details.get("cache_read") or 0
    written = sum(details.get(kind) or 0 for kind in _CACHE_WRITES)
    return Counter(
        input=max(usage["input_tokens"] - read - written, 0),
        output=usage.get("output_tokens") or 0,
        reasoning=(usage.get("output_token_details") or {}).get("reasoning") or 0,
        cache_read=read,
        cache_write=written,
    )


def _took(entry: dict[str, object]) -> float:
    requests = entry.get("requests")
    if isinstance(requests, list) and requests:
        return sum(request.get("seconds") or 0 for request in requests)
    started, finished = entry.get("started_at"), entry.get("finished_at")
    if not started or not finished:
        return 0
    ended = datetime.fromisoformat(str(finished))
    took = (ended - datetime.fromisoformat(str(started))).total_seconds()
    # The host's clock may have been set back in between.
    return max(took, 0)


def _rows(log: object) -> list[dict[str, object]]:
    counts: dict[tuple[str, ...], Counter[str]] = {}
    seconds: dict[tuple[str, ...], float] = {}
    for role, started, entry in _entries(log, "", None):
        found = _tokens(entry["usage"])
        requests = entry.get("requests") or []
        failed = sum("failed" in request for request in requests)  # type: ignore[union-attr]
        if not found.total() and not failed:
            continue
        found["failed"] = failed
        found["requests"] = len(requests) - failed if requests else 1  # type: ignore[arg-type]
        moment = datetime.fromisoformat(started).astimezone(UTC)
        effort = (entry.get("settings") or {}).get("effort") or ""  # type: ignore[union-attr]
        key = (moment.strftime("%Y-%m-%dT%H"), role, str(entry["model"]), effort)
        counts.setdefault(key, Counter()).update(found)
        seconds[key] = seconds.get(key, 0) + _took(entry)
    return [
        {
            **dict(zip(_KEY, key, strict=True)),
            **{name: found[name] for name in _COUNTS},
            "seconds": round(seconds[key], 1),
        }
        for key, found in counts.items()
    ]


def _repository(bind: sa.Connection, host: str, slug: str) -> int:
    owner, name = slug.split("/", 1)
    names = {"host": host, "owner": owner, "name": name}
    bind.execute(
        sa.text(
            "INSERT INTO repositories (host, owner, name) "
            "VALUES (:host, :owner, :name) ON CONFLICT (host, owner, name) DO NOTHING"
        ),
        names,
    )
    found = bind.execute(
        sa.text(
            "SELECT id FROM repositories "
            "WHERE host = :host AND owner = :owner AND name = :name"
        ),
        names,
    )
    return int(found.scalar_one())


def upgrade() -> None:
    """Fill the hours from the logs still kept; the totals per day go.

    They held tokens spent on earlier days, so they are not carried over.
    """
    op.create_table(
        "usage",
        sa.Column("issue_repository_id", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("hour", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("effort", sa.Text(), nullable=False),
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("seconds", sa.Float(), nullable=False),
        *(sa.Column(name, sa.Integer(), nullable=False) for name in _COUNTS),
        sa.CheckConstraint(
            " AND ".join(f"{name} >= 0" for name in ("seconds", *_COUNTS)),
            name=op.f("ck_usage_counts"),
        ),
        sa.ForeignKeyConstraint(
            ["issue_repository_id"],
            ["repositories.id"],
            name=op.f("fk_usage_issue_repository_id_repositories"),
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name=op.f("fk_usage_repository_id_repositories"),
        ),
        sa.PrimaryKeyConstraint(
            "issue_repository_id", "number", *_KEY, name=op.f("pk_usage")
        ),
    )
    op.create_index("usage_by_repository", "usage", ["repository_id", "hour"])
    bind = op.get_bind()
    names = ("issue", "number", "repository", "seconds", *_KEY, *_COUNTS)
    insert = sa.text(
        "INSERT INTO usage (issue_repository_id, number, repository_id, seconds, "  # noqa: S608
        f"{', '.join((*_KEY, *_COUNTS))}) VALUES (:{', :'.join(names)})"
    )
    issues = bind.execute(
        sa.text(
            "SELECT issues.id, issues.repository_id, issues.number, issues.log, "
            "repositories.host, repositories.owner || '/' || repositories.name "
            "FROM issues JOIN repositories ON repositories.id = issues.repository_id "
            "WHERE issues.log IS NOT NULL"
        )
    ).fetchall()
    for issue, origin, number, text, host, slug in issues:
        log = json.loads(text)
        runs = bind.execute(
            sa.text("SELECT started_at, body FROM runs WHERE issue_id = :id"),
            {"id": issue},
        ).fetchall()
        log["runs"] = [{"started_at": at, **json.loads(body)} for at, body in runs]
        rows = _rows(log)
        if rows:
            changed = _repository(bind, host, log.get("repository") or slug)
            key = {"issue": origin, "number": number, "repository": changed}
            bind.execute(insert, [key | row for row in rows])
    op.drop_table("budgets")


def downgrade() -> None:
    """Keep only each day's total, as revision 0011 had."""
    op.create_table(
        "budgets",
        sa.Column("repository_id", sa.Integer(), nullable=False),
        sa.Column("day", sa.Text(), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=False),
        sa.CheckConstraint("tokens >= 0", name=op.f("ck_budgets_tokens")),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repositories.id"],
            name=op.f("fk_budgets_repository_id_repositories"),
        ),
        sa.PrimaryKeyConstraint("repository_id", "day", name=op.f("pk_budgets")),
    )
    op.execute(
        "INSERT INTO budgets (repository_id, day, tokens) "
        "SELECT repository_id, substr(hour, 1, 10), "
        "sum(input + output + cache_read + cache_write) FROM usage GROUP BY 1, 2"
    )
    op.drop_index("usage_by_repository", table_name="usage")
    op.drop_table("usage")

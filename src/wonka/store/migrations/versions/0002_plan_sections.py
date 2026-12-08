"""Keep each plan as JSON sections.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-07
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

# A frozen copy of version 1 of `wonka.store.plan_document`: a shipped
# revision never changes, so it does not follow that module.
_HEADING = "## "
_FENCE = re.compile(r" {0,3}(?P<fence>`{3,}|~{3,})")


def _encode(markdown: str) -> str:
    parts = markdown.split("\n")
    lines = [part + "\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])
    preamble: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    body = preamble
    fence: str | None = None
    for line in lines:
        marker = _FENCE.match(line)
        if marker and fence is None:
            fence = marker["fence"]
        elif marker and fence is not None:
            closing = marker["fence"]
            if (
                closing[0] == fence[0]
                and len(closing) >= len(fence)
                and not line[marker.end() :].strip()
            ):
                fence = None
        elif fence is None and line.startswith(_HEADING) and line.endswith("\n"):
            body = []
            sections.append((line[len(_HEADING) : -1], body))
            continue
        body.append(line)
    return json.dumps(
        {
            "version": 1,
            "preamble": "".join(preamble),
            "sections": [
                {"title": title, "body": "".join(lines)} for title, lines in sections
            ],
        }
    )


def _decode(text: str) -> str:
    document = json.loads(text)
    if document.get("version") != 1:
        raise ValueError(f"unknown plan version {document.get('version')!r}")
    return document["preamble"] + "".join(
        f"{_HEADING}{section['title']}\n{section['body']}"
        for section in document["sections"]
    )


def _convert(convert: Callable[[str], str]) -> None:
    """Rewrite every plan with `convert`, naming the issue whose plan fails."""
    bind = op.get_bind()
    rows = bind.execute(
        sa.text("SELECT id, plan FROM issues WHERE plan IS NOT NULL ORDER BY id")
    ).fetchall()
    for issue, plan in rows:
        try:
            converted = convert(plan)
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            raise ValueError(
                f"The plan of issue row {issue} cannot be converted: {error!r}"
            ) from error
        bind.execute(
            sa.text("UPDATE issues SET plan = :plan WHERE id = :id"),
            {"plan": converted, "id": issue},
        )


def upgrade() -> None:
    _convert(_encode)


def downgrade() -> None:
    _convert(_decode)

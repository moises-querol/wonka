"""Schema revisions a test adds after the shipped ones, as a newer Wonka would.

The root `conftest.py` imports the `add_revision` fixture, so every test
folder can use it.
"""

from __future__ import annotations

import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol

import pytest

from wonka.store import schema


class AddRevision(Protocol):
    """The `add_revision` fixture: id, the revision before, summary, bodies."""

    def __call__(
        self,
        revision: str,
        down_revision: str,
        summary: str,
        upgrade: str,
        downgrade: str | None = None,
    ) -> None: ...


def _clear_revisions() -> None:
    schema._script.cache_clear()
    schema._known.cache_clear()


@pytest.fixture
def add_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[AddRevision]:
    """Add revisions after the shipped ones, as a newer Wonka would have.

    Each is written to a folder of the test's own, which Alembic reads after
    the package's `versions/`. Each takes its id, the revision before it,
    its summary, the body of its `upgrade()`, and optionally the body of its
    `downgrade()`, which raises without one.
    """
    folder = tmp_path / "revisions"
    folder.mkdir()
    monkeypatch.setattr(
        schema, "VERSION_LOCATIONS", (*schema.VERSION_LOCATIONS, folder)
    )

    def add(
        revision: str,
        down_revision: str,
        summary: str,
        upgrade: str,
        downgrade: str | None = None,
    ) -> None:
        body = textwrap.indent(textwrap.dedent(upgrade).strip(), "    ")
        undo = textwrap.indent(
            textwrap.dedent(downgrade or "raise NotImplementedError").strip(), "    "
        )
        (folder / f"{revision}_test.py").write_text(
            f'"""{summary}"""\n\n'
            "import sqlalchemy as sa\nfrom alembic import op\n\n"
            f"revision = {revision!r}\n"
            f"down_revision = {down_revision!r}\n"
            "branch_labels = None\n"
            "depends_on = None\n\n\n"
            f"def upgrade() -> None:\n{body}\n\n\n"
            f"def downgrade() -> None:\n{undo}\n",
            encoding="utf-8",
        )
        _clear_revisions()

    yield add
    monkeypatch.undo()
    _clear_revisions()


# The shipped head, and the ids of test revisions after it, so a test of
# upgrades and downgrades keeps working when a shipped revision is added.
HEAD = schema.head()


def after_head(steps: int) -> str:
    """The id of the test revision `steps` after the shipped head."""
    return f"{int(HEAD) + steps:04d}"


NEXT = after_head(1)

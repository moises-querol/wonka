"""The SQL of `messages`: digests of the last messages printed on each subject."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Sequence

_SEPARATOR = " "


def record(
    connection: sqlite3.Connection, subject: str, texts: Sequence[str]
) -> set[str]:
    """Keep the messages as the subject's last; return the new ones."""
    row = connection.execute(
        "SELECT digest FROM messages WHERE subject = ?", (subject,)
    ).fetchone()
    before = row[0] if row else ""
    digests = {text: hashlib.sha256(text.encode()).hexdigest() for text in texts}
    after = _SEPARATOR.join(digests.values())
    if not after:
        connection.execute("DELETE FROM messages WHERE subject = ?", (subject,))
    elif after != before:
        connection.execute(
            "INSERT INTO messages (subject, digest) VALUES (?, ?) "
            "ON CONFLICT (subject) DO UPDATE SET digest = excluded.digest",
            (subject, after),
        )
    known = before.split(_SEPARATOR)
    return {text for text, digest in digests.items() if digest not in known}

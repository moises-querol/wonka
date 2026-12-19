"""The SQL of `messages`: a digest of the last message printed on each subject."""

from __future__ import annotations

import hashlib
import sqlite3


def record(connection: sqlite3.Connection, subject: str, text: str) -> bool:
    """Keep the message as the subject's last; return whether it is a new one."""
    digest = hashlib.sha256(text.encode()).hexdigest()
    changed = connection.execute(
        "INSERT INTO messages (subject, digest) VALUES (?, ?) "
        "ON CONFLICT (subject) DO UPDATE SET digest = excluded.digest "
        "WHERE digest != excluded.digest",
        (subject, digest),
    ).rowcount
    return changed > 0


def forget(connection: sqlite3.Connection, subject: str) -> None:
    """Delete the subject's last message, if any."""
    connection.execute("DELETE FROM messages WHERE subject = ?", (subject,))

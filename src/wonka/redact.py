"""Keeping what a log saves of a command's output short and free of secrets."""

from __future__ import annotations

import os
import re

# Endings of the names of variables that hold a credential.
SECRET_SUFFIXES = ("_KEY", "_KEY_ID", "_TOKEN", "_SECRET", "_PASSWORD")
OUTPUT_TAIL_CHARS = 4000
_REDACTED = "<redacted>"
# Shorter values of those variables would match ordinary words in the output.
_MIN_SECRET_CHARS = 8
# A whole run of name characters with a credential word in it. The run is
# matched only from its start, looked into once, and taken without
# backtracking, so a long unbroken line costs linear time, not quadratic.
_CREDENTIAL_NAME = (
    r"(?<![\w.-])(?=[\w.-]*?(?:passw(?:or)?d|pwd|secret|token|api[_-]?key"
    r"|access[_-]?key|private[_-]?key|credential))[\w.-]*+"
)
_PATTERNS = (
    # A whole private key, or the start of one the output cut off.
    (
        re.compile(
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
            r"(?:.*?-----END [A-Z ]*PRIVATE KEY-----|.*)",
            re.DOTALL,
        ),
        _REDACTED,
    ),
    # The user and password in a URL.
    (re.compile(r"(?<=://)[^/\s:@]+:[^/\s@]+(?=@)"), _REDACTED),
    (re.compile(r"(?i)(\bauthorization[\"']?\s*[:=]\s*)[^\n]+"), rf"\1{_REDACTED}"),
    (re.compile(r"(?i)\b(bearer|basic)\s+[\w.~+/=-]{8,}"), rf"\1 {_REDACTED}"),
    # `password=...`, `"api_key": "..."`, and the like.
    (
        re.compile(
            rf"(?i)({_CREDENTIAL_NAME}[\"']?\s*(?::|=)\s*)"
            r"(\"[^\"\n]*\"|'[^'\n]*'|[^\s,;&]+)"
        ),
        rf"\1{_REDACTED}",
    ),
    # Credentials recognizable by their own form: GitHub, model providers, AWS,
    # Slack, and signed web tokens.
    (
        re.compile(
            r"\b(?:gh[pousr]_\w{20,}|github_pat_\w{20,}|sk-[\w-]{20,}"
            r"|(?:AKIA|ASIA)[A-Z0-9]{16}|xox[abprs]-[\w-]{10,}"
            r"|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]{10,})\b"
        ),
        _REDACTED,
    ),
)


def redact(text: str) -> str:
    """Remove the credentials Wonka can recognize; this is a net, not a boundary.

    Values of this process's credential variables go first, then what looks
    like a credential whichever variable or file it came from.
    """
    values = {
        value
        for name, value in os.environ.items()
        if name.endswith(SECRET_SUFFIXES) and len(value) >= _MIN_SECRET_CHARS
    }
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, _REDACTED)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def log_tail(text: str) -> str:
    """Return the end of an output or error, as a log may save it.

    Redacting comes first, so the cut cannot hide the start of a secret.
    """
    return redact(text)[-OUTPUT_TAIL_CHARS:]

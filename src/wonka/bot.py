"""The name Wonka gives to everything it does automatically."""

from __future__ import annotations

from wonka.git import Identity

NAME = "wonka[bot]"
# The address belongs to no GitHub account, so commits link to nobody's profile.
IDENTITY = Identity(NAME, "wonka-bot@noreply.invalid")


def sign(text: str, name: str) -> str:
    """End text Wonka posts on GitHub with the name it acts under."""
    return f"{text.rstrip()}\n\n— {name}"

"""The name Wonka gives to everything it does automatically."""

from __future__ import annotations

from wonka.git import Identity

NAME = "wonka[bot]"
# The address belongs to no GitHub account, so commits link to nobody's profile.
IDENTITY = Identity(NAME, "wonka-bot@noreply.invalid")


class UserAccount:
    """Act on GitHub as the owner of `GH_TOKEN` or of the `gh auth login` session.

    GitHub shows that user for every request and push, so Wonka marks its
    commits and posts with its own name.
    """

    def name(self) -> str:
        return NAME

    def environment(self, slug: str) -> dict[str, str]:
        return {}

    def identity(self, slug: str) -> Identity:
        return IDENTITY


def sign(text: str, name: str) -> str:
    """End text Wonka posts on GitHub with the name it acts under."""
    return f"{text.rstrip()}\n\n— {name}"

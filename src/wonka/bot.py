"""The name Wonka gives to everything it does automatically."""

from __future__ import annotations

from wonka.git import Identity

NAME = "wonka[bot]"
# Hidden in what Wonka posts, so it is never read back as a person's comment.
REPLY_MARKER = "<!-- wonka -->"
# What the first line of a comment that commands Wonka starts with.
COMMAND_PREFIX = "/wonka"
# The address belongs to no GitHub account, so commits link to nobody's profile.
IDENTITY = Identity(NAME, "wonka-bot@noreply.invalid")


def identity(domain: str | None) -> Identity:
    """Name Wonka's commits, with an address at the domain when one is given."""
    return Identity(NAME, f"wonka-bot@{domain}") if domain else IDENTITY


def sign(text: str, name: str) -> str:
    """End text Wonka posts on GitHub with the name it acts under."""
    return f"{text.rstrip()}\n\n— {name}"


def is_command(body: str) -> bool:
    """Whether a comment is a `/wonka` command, which no model ever reads."""
    return body.lstrip().startswith(COMMAND_PREFIX)


def command_words(body: str) -> list[str]:
    """Split a command into its name and the rest of the comment, if any."""
    return body.lstrip().removeprefix(COMMAND_PREFIX).split(maxsplit=1)


def command_name(body: str) -> str:
    """The name of a command, in lower case; empty after a bare `/wonka`."""
    words = command_words(body)
    return words[0].lower() if words else ""

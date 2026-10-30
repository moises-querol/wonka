"""The name Wonka gives to everything it does automatically."""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import TypeVar

from wonka.git import Comment, GitError, Identity, Trust

NAME = "wonka[bot]"
# Hidden in what Wonka posts, so it is never read back as a person's comment.
REPLY_MARKER = "<!-- wonka -->"
# What the first line of a comment that commands Wonka starts with.
COMMAND_PREFIX = "/wonka"
# The address belongs to no GitHub account, so commits link to nobody's profile.
IDENTITY = Identity(NAME, "wonka-bot@noreply.invalid")
T = TypeVar("T")


def identity(domain: str | None) -> Identity:
    """Name Wonka's commits, with an address at the domain when one is given."""
    return Identity(NAME, f"wonka-bot@{domain}") if domain else IDENTITY


def sign(text: str, name: str) -> str:
    """End text Wonka posts on GitHub with the name it acts under."""
    return f"{text.rstrip()}\n\n— {name}"


def signed_reply(text: str, name: str) -> str:
    """Sign text Wonka posts, and mark it so it is never read back as a comment."""
    return f"{sign(text, name)}\n\n{REPLY_MARKER}"


def post(action: str, call: Callable[[], T]) -> T | None:
    """Make a GitHub write whose failure is printed rather than raised."""
    try:
        return call()
    except GitError as error:
        print(f"Could not {action}: {error}", file=sys.stderr)
        return None


def attempt(action: str, call: Callable[[], object]) -> bool:
    """Make a GitHub write as `post` does; return whether it succeeded."""
    try:
        call()
    except GitError as error:
        print(f"Could not {action}: {error}", file=sys.stderr)
        return False
    return True


def is_command(body: str) -> bool:
    """Whether a comment is a `/wonka` command, which no model ever reads."""
    return body.lstrip().startswith(COMMAND_PREFIX)


def is_trusted_command(comment: Comment, trust: Trust) -> bool:
    """Whether a person whose role is trusted wrote a `/wonka` command.

    Logins trusted only by name, such as review bots, cannot command.
    """
    return (
        is_command(comment.body)
        and REPLY_MARKER not in comment.body
        and comment.association in trust.associations
    )


def command_words(body: str) -> list[str]:
    """Split a command into its name and the rest of the comment, if any."""
    return body.lstrip().removeprefix(COMMAND_PREFIX).split(maxsplit=1)


def command_name(body: str) -> str:
    """The name of a command, in lower case; empty after a bare `/wonka`."""
    words = command_words(body)
    return words[0].lower() if words else ""

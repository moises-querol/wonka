"""The name Wonka gives to everything it does automatically."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TypeVar

from wonka.git import Comment, GitError, Identity, Trust
from wonka.output import print_warning

NAME = "wonka[bot]"
# Hidden in what Wonka posts, so it is never read back as a person's comment.
REPLY_MARKER = "<!-- wonka -->"
# What the first line of a comment that commands Wonka starts with.
COMMAND_PREFIX = "/wonka"
# The address belongs to no GitHub account, so commits link to nobody's profile.
IDENTITY = Identity(NAME, "wonka-bot@noreply.invalid")
# The @mentions a comment opens with, and each login or team among them.
_OPENING_MENTIONS = re.compile(r"\s*((?:@[\w-]+(?:/[\w.-]+)?(?:\[bot\])?[\s,:]*)+)")
_MENTION = re.compile(r"@([\w-]+(?:/[\w.-]+)?)")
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
        print_warning(f"Could not {action}: {error}")
        return None


def attempt(action: str, call: Callable[[], object]) -> bool:
    """Make a GitHub write as `post` does; return whether it succeeded."""
    try:
        call()
    except GitError as error:
        print_warning(f"Could not {action}: {error}")
        return False
    return True


def is_command(body: str) -> bool:
    """Whether a comment is a `/wonka` command, which no model ever reads."""
    return body.lstrip().startswith(COMMAND_PREFIX)


def _opening_mentions(body: str) -> set[str]:
    """The accounts a comment opens by mentioning, in lower case without `[bot]`."""
    match = _OPENING_MENTIONS.match(body)
    return {name.lower() for name in _MENTION.findall(match[1])} if match else set()


def addressed_to_bots(body: str, logins: frozenset[str]) -> bool:
    """Whether a comment opens with @mentions of trusted bots alone.

    Such a comment, like `@coderabbitai review`, is for those bots. Of
    `logins`, in lower case, only those ending in `[bot]` count, matched
    without that suffix, which a mention leaves out.
    """
    mentioned = _opening_mentions(body)
    bots = {login.removesuffix("[bot]") for login in logins if login.endswith("[bot]")}
    return bool(mentioned) and mentioned <= bots


def mentions(body: str, name: str) -> bool:
    """Whether a comment @mentions the account `name` anywhere, ignoring case.

    A mention leaves out a bot's `[bot]` suffix, and `@wonka` is not a mention
    of `wonka` inside `@wonkatron`, `@acme/wonka`, or `@wonka/team`.
    """
    login = re.escape(name.removesuffix("[bot]"))
    pattern = rf"(?<![\w/-])@{login}(?:\[bot\])?(?![\w/-])"
    return re.search(pattern, body, re.IGNORECASE) is not None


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

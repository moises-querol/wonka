"""The repository's own guidelines, as a section of an agent's request."""

from __future__ import annotations

import re

from wonka import prompts
from wonka.git import Repository

MAX_GUIDELINES_CHARS = 20_000
_FENCED_BLOCK = re.compile(r"^```[^\n]*\n(.*?)^```", re.MULTILINE | re.DOTALL)
_CODE_SPAN = re.compile(r"`([^`\n]+)`")


def normalized_command(text: str) -> str:
    """Drop a trailing `# comment` and collapse whitespace."""
    return " ".join(text.split(" #", 1)[0].split())


def guideline_commands(repository: Repository) -> frozenset[str]:
    """Return what the guidelines write as code: each code span and block line.

    Most are commands, such as `make lint`; the rest fail to run.
    """
    commands: set[str] = set()
    for _, text in repository.guidelines():
        lines = [
            line for block in _FENCED_BLOCK.findall(text) for line in block.splitlines()
        ]
        spans = _CODE_SPAN.findall(_FENCED_BLOCK.sub("", text))
        commands.update(normalized_command(item) for item in [*lines, *spans])
    commands.discard("")
    return frozenset(commands)


def guidelines_section(repository: Repository) -> str:
    """Fence each of the repository's guideline files, if it has any.

    Beyond `MAX_GUIDELINES_CHARS` in all, the files are cut, and the section
    says so.
    """
    pieces: list[str] = []
    left = MAX_GUIDELINES_CHARS
    cut = False
    for name, text in repository.guidelines():
        text = text.rstrip()
        if len(text) > left:
            text, cut = text[:left], True
        if text:
            pieces.append(prompts.fence("guidelines", text, path=name))
        left -= len(text)
    if not pieces:
        return ""
    note = (
        f"\n\nThe guidelines were cut at {MAX_GUIDELINES_CHARS} characters."
        if cut
        else ""
    )
    return (
        "The repository's guidelines for contributors:\n" + "\n\n".join(pieces) + note
    )

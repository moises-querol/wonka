"""The repository's own guidelines, as a section of an agent's request."""

from __future__ import annotations

from wonka import prompts
from wonka.git import Repository

MAX_GUIDELINES_CHARS = 20_000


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

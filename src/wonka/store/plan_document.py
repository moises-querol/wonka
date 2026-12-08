"""A plan's Markdown as the JSON document the store keeps in `issues.plan`.

The document splits the plan at its `## ` headings:

    {"version": 1, "preamble": "<text before the first heading>",
     "sections": [{"title": "Summary", "body": "<text up to the next one>"}]}

A heading is a whole line that starts with `## ` outside a fenced code block
and ends with a line break; its title is the rest of the line, a carriage
return included. Everything else, `###` headings and fences among it, stays
in a body, so `decode_plan(encode_plan(text)) == text` for every string.
"""

from __future__ import annotations

import json
import re

VERSION = 1
_HEADING = "## "
# A line that opens or closes a fenced code block, after up to three spaces.
_FENCE = re.compile(r" {0,3}(?P<fence>`{3,}|~{3,})")


def _lines(text: str) -> list[str]:
    """The text's lines, each with its line break; the last may have none."""
    parts = text.split("\n")
    return [part + "\n" for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def encode_plan(markdown: str) -> str:
    """Return the JSON document of a plan's Markdown."""
    preamble: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    body = preamble
    fence: str | None = None
    for line in _lines(markdown):
        marker = _FENCE.match(line)
        if marker and fence is None:
            fence = marker["fence"]
        elif marker and fence is not None:
            closing = marker["fence"]
            if (
                closing[0] == fence[0]
                and len(closing) >= len(fence)
                and not line[marker.end() :].strip()
            ):
                fence = None
        elif fence is None and line.startswith(_HEADING) and line.endswith("\n"):
            body = []
            sections.append((line[len(_HEADING) : -1], body))
            continue
        body.append(line)
    return json.dumps(
        {
            "version": VERSION,
            "preamble": "".join(preamble),
            "sections": [
                {"title": title, "body": "".join(lines)} for title, lines in sections
            ],
        }
    )


def _text(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"The plan's {where} is {value!r}, not text.")
    return value


def decode_plan(text: str) -> str:
    """Return the Markdown of a plan's JSON document.

    Raises `ValueError` naming what is wrong with a document that is no plan.
    """
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"The plan is not JSON: {error}") from error
    if not isinstance(document, dict) or set(document) != {
        "version",
        "preamble",
        "sections",
    }:
        raise ValueError(
            f"The plan is not a document of version, preamble and sections: {text!r}"
        )
    if document["version"] != VERSION or isinstance(document["version"], bool):
        raise ValueError(f"The plan has unknown version {document['version']!r}.")
    if not isinstance(document["sections"], list):
        raise ValueError(f"The plan's sections are {document['sections']!r}, no list.")
    markdown = [_text(document["preamble"], "preamble")]
    for index, section in enumerate(document["sections"]):
        if not isinstance(section, dict) or set(section) != {"title", "body"}:
            raise ValueError(f"The plan's section {index} is {section!r}.")
        title = _text(section["title"], f"section {index} title")
        if "\n" in title:
            raise ValueError(
                f"The plan's section {index} title {title!r} has a line break."
            )
        markdown += [
            _HEADING,
            title,
            "\n",
            _text(section["body"], f"section {index} body"),
        ]
    return "".join(markdown)

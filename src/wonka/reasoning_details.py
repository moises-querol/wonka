"""The reasoning an OpenAI-compatible server streams as `reasoning_details`.

OpenRouter returns a model's reasoning as a list of entries and wants it back
unchanged on the assistant message of a later tool-calling turn. It streams each
entry in fragments that share the entry's `type` and `index`; the OpenAI client
drops them, and LangChain's own merge of streamed chunks would join their other
strings, such as `format`, so the fragments are kept wrapped and joined here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

# Where a message keeps the fragments its server streamed, in order.
FRAGMENTS = "reasoning_details_fragments"
# The fields a fragment streams in parts; the others repeat or come once.
_STREAMED = ("text", "summary")


def wrapped(chunk: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the reasoning fragments of one streamed chunk, wrapped.

    Wrapped, they carry no `index`, so LangChain appends them in order.
    """
    return [
        {"fragment": fragment}
        for choice in chunk.get("choices") or []
        for fragment in (choice.get("delta") or {}).get("reasoning_details") or []
    ]


def joined(fragments: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Join the wrapped fragments of each entry back into the entry."""
    entries: list[dict[str, Any]] = []
    for wrapper in fragments:
        fragment = wrapper["fragment"]
        last = entries[-1] if entries else None
        if (
            last is None
            or fragment.get("index") is None
            or (last.get("type"), last.get("index"))
            != (fragment.get("type"), fragment.get("index"))
        ):
            entries.append(dict(fragment))
            continue
        for key, value in fragment.items():
            if key in _STREAMED and isinstance(value, str):
                last[key] = (last.get(key) or "") + value
            elif value is not None:
                last[key] = value
    return entries

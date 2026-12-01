"""Finding the conflicts an update left in a file, and the lines around them."""

from __future__ import annotations

import re
from collections.abc import Sequence

# The lines git puts around each side of a conflict.
CONFLICT_MARKER = re.compile(r"^(?:<{7}|>{7})(?: |$)", re.MULTILINE)
# Lines kept around each conflict when a request shows it.
HUNK_CONTEXT = 3


def conflict_ranges(lines: Sequence[str]) -> list[tuple[int, int]]:
    """Return the line ranges of the conflicts in lines, with the lines around them.

    Conflicts close enough to share those lines come back as one range.
    """
    ranges: list[tuple[int, int]] = []
    start = None
    for index, line in enumerate(lines):
        if line.startswith("<<<<<<<") and CONFLICT_MARKER.match(line):
            start = index if start is None else start
        elif start is not None and line.startswith(">>>>>>>"):
            first = max(start - HUNK_CONTEXT, 0)
            last = min(index + 1 + HUNK_CONTEXT, len(lines))
            if ranges and first <= ranges[-1][1]:
                first = ranges.pop()[0]
            ranges.append((first, last))
            start = None
    if start is not None:
        ranges.append((max(start - HUNK_CONTEXT, 0), len(lines)))
    return ranges

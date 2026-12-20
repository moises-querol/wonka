"""Versions in order, and cargo's ranges of them.

The order is that of semantic versioning. The ranges are those of
https://doc.rust-lang.org/cargo/reference/specifying-dependencies.html.
"""

from __future__ import annotations

import re
from typing import NamedTuple

_NUMBER = r"(?:0|[1-9]\d*)"
_VERSION = re.compile(
    r"(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?", re.ASCII
)
_COMPARATOR = re.compile(
    rf"(\^|~|=|[<>]=?)? ?({_NUMBER})(?:\.({_NUMBER})(?:\.({_NUMBER})"
    r"(?:-([0-9A-Za-z]+(?:[.-][0-9A-Za-z]+)*))?)?)?",
    re.ASCII,
)
_WILDCARD = re.compile(
    rf"({_NUMBER})(?:\.\*){{1,2}}|({_NUMBER})\.({_NUMBER})\.\*", re.ASCII
)
_OF_WILDCARD = ".*"
_ANY = "*"
Triple = tuple[int, int, int]
_LAST: Triple = (2**64, 0, 0)
# The numbers, whether it is a release, and the parts of a prerelease.
Precedence = tuple[int, int, int, bool, list[tuple[int, int, str]]]


def precedence(version: str) -> Precedence:
    """Return a key that orders versions, the oldest first."""
    found = _VERSION.fullmatch(version)
    if not found:
        raise ValueError("it names a version that is not one")
    major, minor, patch, before = found.groups()
    parts = [
        (0, int(part), "") if part.isdecimal() else (1, 0, part)
        for part in (before or "").split(".")
    ]
    return int(major), int(minor), int(patch), before is None, parts


class _Comparator(NamedTuple):
    """One part of a range; `numbers` are those given, at most three."""

    operator: str
    numbers: tuple[int, ...]
    prerelease: str

    def allows(self, version: Precedence) -> bool:
        numbers = version[:3]
        low, after = self._triple(), self._after()
        if self.operator in ("", "^", "~", _OF_WILDCARD) or len(self.numbers) < len(
            numbers
        ):
            match self.operator:
                case ">":
                    return numbers >= after
                case ">=":
                    return numbers >= low
                case "<":
                    return numbers < low
                case "<=":
                    return numbers < after
                case _:
                    return version >= self._exact() and numbers < after
        exact = self._exact()
        return {
            "=": version == exact,
            ">": version > exact,
            ">=": version >= exact,
            "<": version < exact,
            "<=": version <= exact,
        }[self.operator]

    def names_prerelease_of(self, version: Precedence) -> bool:
        return bool(self.prerelease) and self._triple() == version[:3]

    def _triple(self) -> Triple:
        major, minor, patch = (*self.numbers, 0, 0, 0)[:3]
        return major, minor, patch

    def _exact(self) -> Precedence:
        before = f"-{self.prerelease}" if self.prerelease else ""
        return precedence(f"{'.'.join(map(str, self._triple()))}{before}")

    def _after(self) -> Triple:
        """Return the first version after those that count as the same."""
        major, minor, patch = self._triple()
        caret = self.operator in ("", "^")
        if not self.numbers:
            return _LAST
        if len(self.numbers) == 1 or (caret and major):
            return major + 1, 0, 0
        if len(self.numbers) == 2 or not caret or minor:
            return major, minor + 1, 0
        return major, minor, patch + 1


def _comparators(text: str) -> list[_Comparator]:
    if text == _ANY:
        return [_Comparator(_OF_WILDCARD, (), "")]
    found = []
    for part in text.split(","):
        item = part.strip(" ")
        if match := _WILDCARD.fullmatch(item):
            operator, numbers, before = _OF_WILDCARD, match.groups(), ""
        elif match := _COMPARATOR.fullmatch(item):
            operator, *numbers, before = match.groups()
        else:
            raise ValueError("a part of it is no range")
        given = tuple(int(number) for number in numbers if number is not None)
        found.append(_Comparator(operator or "", given, before or ""))
    return found


def allows(text: str, version: str) -> bool:
    """Whether cargo's range takes a version; `ValueError` when it is none.

    As in cargo, a prerelease needs a part that names one of the same numbers.
    """
    comparators, place = _comparators(text), precedence(version)
    released = place[3]
    return all(item.allows(place) for item in comparators) and (
        released or any(item.names_prerelease_of(place) for item in comparators)
    )

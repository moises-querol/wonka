"""Versions in order, and the ranges cargo takes."""

from __future__ import annotations

from itertools import pairwise

import pytest

from wonka.dependencies.semver import allows, precedence


def test_versions_are_ordered() -> None:
    ordered = ["0.9.0", "1.0.0-alpha", "1.0.0-alpha.2", "1.0.0-alpha.10"]
    ordered += ["1.0.0-alpha.beta", "1.0.0", "1.9.0", "1.10.0"]

    for older, newer in pairwise(ordered):
        assert precedence(older) < precedence(newer)
    assert precedence("1.0.0+a") == precedence("1.0.0")


# The cases of cargo's reference, and of the crate it reads ranges with.
@pytest.mark.parametrize(
    ("text", "inside", "outside"),
    [
        ("1.2.3", ["1.2.3", "1.9.0"], ["1.2.2", "2.0.0"]),
        ("^1.2", ["1.2.0", "1.9.0"], ["1.1.9", "2.0.0"]),
        ("1", ["1.0.0", "1.9.0"], ["0.9.0", "2.0.0"]),
        ("0.2.3", ["0.2.3", "0.2.9"], ["0.2.2", "0.3.0"]),
        ("0.2", ["0.2.0", "0.2.9"], ["0.1.9", "0.3.0"]),
        ("0.0.3", ["0.0.3"], ["0.0.2", "0.0.4"]),
        ("0.0", ["0.0.0", "0.0.9"], ["0.1.0"]),
        ("0", ["0.0.1", "0.9.0"], ["1.0.0"]),
        ("~1.2.3", ["1.2.3", "1.2.9"], ["1.2.2", "1.3.0"]),
        ("~1.2", ["1.2.0"], ["1.3.0"]),
        ("~1", ["1.0.0", "1.9.0"], ["2.0.0"]),
        ("*", ["0.0.1", "9.0.0"], ["1.0.0-rc.1"]),
        ("1.*", ["1.0.0", "1.9.0"], ["2.0.0"]),
        ("1.2.*", ["1.2.0", "1.2.9"], ["1.3.0"]),
        ("=1.2.3", ["1.2.3"], ["1.2.4"]),
        ("= 1.2", ["1.2.0", "1.2.9"], ["1.3.0"]),
        (">1.2.3", ["1.2.4"], ["1.2.3"]),
        (">1.2", ["1.3.0"], ["1.2.9"]),
        (">= 1.2, < 1.5", ["1.2.0", "1.4.9"], ["1.1.0", "1.5.0"]),
        (">=1.2,<=1.5", ["1.5.9"], ["1.6.0"]),
        ("<=1.2.3", ["1.2.3"], ["1.2.4"]),
        ("<1.2.3", ["1.2.2"], ["1.2.3"]),
        ("1.0.0-rc.1", ["1.0.0-rc.2", "1.0.0"], ["1.0.0-beta", "1.1.0-rc.1"]),
        ("=1.0.0-rc.1", ["1.0.0-rc.1"], ["1.0.0"]),
    ],
)
def test_a_range_takes_what_cargo_would(
    text: str, inside: list[str], outside: list[str]
) -> None:
    assert [item for item in [*inside, *outside] if allows(text, item)] == inside

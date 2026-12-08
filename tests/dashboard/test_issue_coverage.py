"""Every field of the log reaches the issue page, or is hidden by name.

The test builds a log holding every key of `Log` and of the types it holds,
`Run`, `Round`, `Refactor` and the rest, then changes one value at a time
and checks that the page's data changes too. A field added to the log later
fails here until the page shows it or `HIDDEN_FIELDS` names it.
"""

from __future__ import annotations

import ast
import copy
import inspect
import sys
import types
from dataclasses import dataclass
from functools import cache
from typing import Any, Literal, Union, get_args, get_origin, get_type_hints

from typing_extensions import is_typeddict

from wonka.dashboard.issue import HIDDEN_FIELDS, read_page
from wonka.git import GITHUB_COM, IssueReference
from wonka.workspace.log import LOG_VERSION, Log

ISSUE = IssueReference.from_slug("acme/widgets", 7, GITHUB_COM)
START = "2026-12-01T10:00:00+00:00"
FINISH = "2026-12-01T10:05:00+00:00"


@dataclass(frozen=True)
class Leaf:
    """One value of the sample log: where it is, its field, and its type."""

    path: tuple[str | int, ...]
    name: str
    hint: Any


@cache
def _bases(cls: type) -> tuple[type, ...]:
    """The TypedDicts `cls` names as its bases, read from its source.

    Python 3.11 keeps no record of a TypedDict's bases on the class.
    """
    module = sys.modules[cls.__module__]
    for node in ast.walk(ast.parse(inspect.getsource(module))):
        if isinstance(node, ast.ClassDef) and node.name == cls.__name__:
            names = [base.id for base in node.bases if isinstance(base, ast.Name)]
            bases = (getattr(module, name) for name in names)
            return tuple(base for base in bases if is_typeddict(base))
    raise LookupError(f"no class {cls.__name__} in {module.__name__}")


def _owner(cls: type, key: str) -> str:
    """The name of the TypedDict that declares `key`, through its bases."""
    for base in _bases(cls):
        if key in get_type_hints(base):
            return _owner(base, key)
    return cls.__name__


def _arm(hint: Any) -> Any:
    """The first type of a union that is not None."""
    if get_origin(hint) in (Union, types.UnionType):
        return next(arm for arm in get_args(hint) if arm is not type(None))
    return hint


def _object_sample(key: str) -> dict[str, object]:
    """A sample of a value typed `dict[str, object]`, by the field it fills."""
    if key == "usage":
        return {"input_tokens": 10, "output_tokens": 5}
    if key == "requests":
        return {"input": 3, "output": 2, "seconds": 1.5}
    return {"tool": "read_file", "path": "a.py", "turn": 1}


class _Sampler:
    """Builds a valid log with every field, and lists its leaves."""

    def __init__(self) -> None:
        self.leaves: list[Leaf] = []

    def typed(self, cls: type, path: tuple[str | int, ...]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, hint in get_type_hints(cls).items():
            name = f"{_owner(cls, key)}.{key}"
            if name == "LogFields.superseded_work" and "superseded_work" in path:
                continue
            if name in HIDDEN_FIELDS:
                # A hidden field is one leaf, whatever it holds.
                self.leaves.append(Leaf((*path, key), name, hint))
                value[key] = _Sampler().value(hint, key, (*path, key), name)
                continue
            value[key] = self.value(hint, key, (*path, key), name)
        return value

    def value(self, hint: Any, key: str, path: tuple[str | int, ...], name: str) -> Any:
        hint = _arm(hint)
        origin = get_origin(hint)
        if is_typeddict(hint):
            return self.typed(hint, path)
        if origin is list:
            return [self.value(get_args(hint)[0], key, (*path, 0), name)]
        if origin is dict and get_args(hint)[1] is not object:
            item = (*path, "review.model")
            return {"review.model": self.value(get_args(hint)[1], key, item, name)}
        self.leaves.append(Leaf(path, name, hint))
        if origin is dict:
            return _object_sample(key)
        if origin is Literal:
            return get_args(hint)[0]
        if key == "version":
            return LOG_VERSION
        if key.endswith("_at"):
            return FINISH if key == "finished_at" else START
        if hint is bool:
            return False
        if hint is int:
            return 1
        return f"{name} sample"


def _changed(value: Any, hint: Any) -> Any:
    """Another valid value of the same type as `value`."""
    if get_origin(hint) is Literal:
        others = [choice for choice in get_args(hint) if choice != value]
        if others:
            return others[0]
    if isinstance(value, bool):
        return not value
    if isinstance(value, int | float):
        return value + 1
    if isinstance(value, dict):
        return {key: _changed(item, None) for key, item in value.items()}
    if value in (START, FINISH):
        return value.replace("T10:0", "T09:5")
    return f"{value} changed"


def _sample_log() -> tuple[dict[str, Any], list[Leaf]]:
    sampler = _Sampler()
    log = sampler.typed(Log, ())
    return log, sampler.leaves


def _with(log: dict[str, Any], leaf: Leaf, value: Any) -> dict[str, Any]:
    changed = copy.deepcopy(log)
    target: Any = changed
    for step in leaf.path[:-1]:
        target = target[step]
    target[leaf.path[-1]] = value
    return changed


def _at(log: Any, leaf: Leaf) -> Any:
    for step in leaf.path:
        log = log[step]
    return log


def _shown(log: dict[str, Any]) -> dict[str, Any]:
    """The page's data of the log, without its raw copy of the log."""
    page = read_page(ISSUE, log, "## Summary\nDo it.\n")
    assert page.log_error is None, page.log_error
    return page.model_dump(exclude={"raw_log"})


def test_the_sample_log_reads_with_every_part() -> None:
    log, leaves = _sample_log()

    page = read_page(ISSUE, log, None)

    assert page.log_error is None
    assert page.log is not None
    assert page.log.superseded_work is not None
    names = {leaf.name for leaf in leaves}
    assert {
        "Round.report",
        "Refactor.outcome",
        "Tests.output_tail",
        "LogFields.status",
        "AgentEntry.tool_calls",
        "Criterion.evidence",
    } <= names


def test_every_log_field_reaches_the_page_or_is_hidden_by_name() -> None:
    log, leaves = _sample_log()
    shown = _shown(log)

    unseen = [
        f"{leaf.name} at {'/'.join(map(str, leaf.path))}"
        for leaf in leaves
        if leaf.name not in HIDDEN_FIELDS
        and _shown(_with(log, leaf, _changed(_at(log, leaf), leaf.hint))) == shown
    ]

    assert unseen == []


def test_every_hidden_field_is_a_field_of_the_log() -> None:
    _, leaves = _sample_log()

    assert set(HIDDEN_FIELDS) <= {leaf.name for leaf in leaves}


def test_a_hidden_field_does_not_reach_the_page() -> None:
    log, leaves = _sample_log()
    shown = _shown(log)

    leaf = next(leaf for leaf in leaves if leaf.name == "AddressedComment.id")

    assert _shown(_with(log, leaf, 999)) == shown

"""The packages a plan asks Wonka to add, under its `## Dependencies` section.

The section is untrusted text that a model wrote, so it is read strictly: each
package is a `### <name>` subsection with the fields below and nothing else,
and anything that is not a plain registry name, Go module path, or version
range makes the plan invalid. The reason is for the reader of the plan only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from wonka import settings
from wonka.dependencies import cargo, golang, node, python
from wonka.dependencies.resolution import Request
from wonka.lockfiles.model import shown
from wonka.plan.document import parse_plan
from wonka.plan.sections import DEPENDENCIES, FOR_A_PERSON, carried_out
from wonka.toolchain import (
    CUSTOM,
    GO,
    NODE,
    PYTHON,
    ROOT,
    RUST,
    Toolchain,
    default_install,
)

_MAX_NAME_CHARS = 214  # npm's limit, the longest a registry sets.
_MAX_VERSION_CHARS = 100
_MAX_REASON_CHARS = 1000
_NAMES = {
    PYTHON: re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?"),
    NODE: re.compile(r"(?:@[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._-]*"),
    RUST: re.compile(r"[A-Za-z][A-Za-z0-9_-]*"),
    # A host with a dot, then path elements that start with no dot or hyphen.
    GO: re.compile(
        r"[a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)+(?:/[A-Za-z0-9_~][A-Za-z0-9._~-]*)*"
    ),
}
# The official public registries, normalized by `_normal`: a model that takes
# "from PyPI" for a package asks for an unrelated one of that name.
_REGISTRIES = frozenset({"pypi", "npmjs", "crates-io", "proxy-golang-org"})
_SEPARATORS = re.compile(r"[-_.]+")
_SEPARATOR = "-"
# Each refuses, with `ValueError`, what is no range of its language.
_SPECIFIERS = {
    PYTHON: python.specifier,
    NODE: node.specifier,
    GO: golang.specifier,
    RUST: cargo.specifier,
}
_HEADING = "### "
_FIELDS = ("version", "folder", "use", "reason")
_REQUIRED = ("folder", "use", "reason")
_USES = {"runtime": False, "development": True}
_NEVER = (
    "the operator's `[dependencies]` `new_packages` setting leaves every new "
    "package to a person"
)


def requested(plan: str, toolchains: Sequence[Toolchain]) -> tuple[Request, ...]:
    """Return what the plan asks for, in order; nothing without the section.

    `toolchains` are those of the repository the plan changes. Raises
    `ValueError` for a section that cannot be kept, also when Wonka cannot add
    packages there: nothing relies on the model following the prompt.
    """
    bodies = [
        section.body
        for section in parse_plan(plan if plan.endswith("\n") else f"{plan}\n").sections
        if section.title.strip().rstrip("#").strip().lower()
        == DEPENDENCIES.removeprefix("## ").lower()
    ]
    if not bodies:
        return ()
    try:
        if len(bodies) > 1:
            raise ValueError("there is more than one such section")
        if not carried_out(plan):
            raise ValueError("only a plan with steps may ask for packages")
        return _read(bodies[0], toolchains)
    except ValueError as error:
        raise ValueError(
            f"The plan's `{DEPENDENCIES}` section was not accepted: {error}. "
            f"A package Wonka cannot add belongs under `{FOR_A_PERSON}`."
        ) from error


def _read(body: str, toolchains: Sequence[Toolchain]) -> tuple[Request, ...]:
    found: list[tuple[str, dict[str, str]]] = []
    for line in body.splitlines():
        text = line.strip()
        if not text:
            continue
        if text.startswith(_HEADING):
            found.append((_plain(text.removeprefix(_HEADING)), {}))
            continue
        name, colon, value = text.partition(":")
        field = name.strip().lower()
        if not found or not colon or field not in _FIELDS:
            raise ValueError(
                f"the line {shown(text)!r} is neither a `### <name>` heading nor "
                "one of its fields"
            )
        if field in found[-1][1]:
            raise ValueError(f"{shown(found[-1][0])} repeats its {field}")
        found[-1][1][field] = _plain(value)
    if not found:
        raise ValueError("it lists no package as a `### <name>` heading")
    requests = tuple(_request(name, fields, toolchains) for name, fields in found)
    places = {(request.folder, request.name) for request in requests}
    if len(places) < len(requests):
        raise ValueError("it lists a package twice for one folder")
    return requests


def _plain(text: str) -> str:
    """Return a value without the code span a model may put around it."""
    text = text.strip()
    if len(text) > 1 and text[0] == text[-1] == "`":
        return text[1:-1].strip()
    return text


def _request(
    name: str, fields: Mapping[str, str], toolchains: Sequence[Toolchain]
) -> Request:
    label = shown(name) or "a package with no name"
    if missing := [field for field in _REQUIRED if not fields.get(field)]:
        raise ValueError(f"{label} has no {' or '.join(missing)}")
    folder = fields["folder"].removesuffix("/") or ROOT
    toolchain = next((item for item in toolchains if item.folder == folder), None)
    if toolchain is None:
        raise ValueError(
            f"{label} names the folder {shown(folder)}, which has no toolchain"
        )
    if reason := unavailable(toolchain):
        raise ValueError(f"{label} cannot be added: {reason}")
    if len(name) > _MAX_NAME_CHARS or not _NAMES[toolchain.name].fullmatch(name):
        raise ValueError(
            f"{label} is not a plain "
            f"{'module path' if toolchain.name == GO else 'registry name'}"
        )
    if _normal(name) in _REGISTRIES:
        raise ValueError(
            f"{label} names a registry, not a package: the heading must name "
            "the package itself"
        )
    version = fields.get("version", "")
    if len(version) > _MAX_VERSION_CHARS:
        raise ValueError(f"{label} has {shown(version)}, which is no version range")
    _SPECIFIERS[toolchain.name](version)
    use = fields["use"].lower()
    if use not in _USES:
        raise ValueError(f"{label} is for neither {' nor '.join(_USES)} use")
    if len(fields["reason"]) > _MAX_REASON_CHARS:
        raise ValueError(f"{label} has a reason that is too long")
    return Request(name, version, folder, development=_USES[use])


def _normal(name: str) -> str:
    """Return a name as PEP 503 compares it: lowercase, one kind of separator."""
    return _SEPARATORS.sub(_SEPARATOR, name.lower())


def unavailable(toolchain: Toolchain) -> str | None:
    """Say why Wonka cannot add a package to a folder, or None if it can."""
    if settings.dependencies().new_packages == "never":
        return _NEVER
    if toolchain.name == CUSTOM or toolchain.install != default_install(toolchain.name):
        return "its folder has install commands of its own"
    return None


def instructions(repositories: Mapping[str, Sequence[Toolchain]]) -> str:
    """Tell the planning agent whether, where, and how it may ask for packages.

    `repositories` maps each repository the plan may change to its toolchains.
    """
    several = len(repositories) > 1
    places = [
        f"- {f'in {slug}, ' if several else ''}the folder `{toolchain.folder}`, "
        f"for {toolchain.name} packages"
        for slug, toolchains in repositories.items()
        for toolchain in toolchains
        if unavailable(toolchain) is None
    ]
    if not places:
        return _CANNOT
    return _CAN.format(places="\n".join(places), names=" or ".join(_USES))


_CANNOT = f"""\
# New packages

Wonka cannot add or update a package for this plan. Write no
`{DEPENDENCIES}` section: a plan that has one is rejected. Adding or updating
a package goes under `{FOR_A_PERSON}`."""
_CAN = f"""\
# New packages

This plan may ask Wonka to add or update packages of the public registries.
Wonka resolves and checks the exact result before it installs it, and a person
decides on what fails a check or what the operator keeps for one; no agent
installs anything. This is possible only for:

{{places}}

Anywhere else, adding or updating a package goes under `{FOR_A_PERSON}`. Ask
only for a package the steps need and neither the repository's dependencies
nor the standard library replaces. List them in one section before `## Steps`,
leaving it out when there are none, with this form and nothing else in it:

```markdown
{DEPENDENCIES}

### <the package's name on its registry, or the Go module path, ending in `/v2` from v2>
Version: <a range, as `>=1.2,<2` in Python, `^1.2` in Node, or `1.2` in Rust,
or for Go one exact version, as `v1.2.3`; left out for any>
Folder: <one of the folders above>
Use: <{{names}}>
Reason: <one line: why what the repository has is not enough>
```

A registry the issue names only by name, such as PyPI, npm, crates.io or the Go
proxy, is that toolchain's official public registry, and never a package. When
the issue means another registry, or it is unclear which one, ask under
`{FOR_A_PERSON}` for the registry's full URL, and ask Wonka for no package from
it.

A heading is the package's own name on its registry. To get a package through
an extra or a feature, as `pyright[nodejs]`, name the package that the extra or
feature adds. A URL, a git reference, a path, an extra, or a command-line
option makes the plan invalid. Wonka changes the manifest and the lock file
itself, so no step does."""

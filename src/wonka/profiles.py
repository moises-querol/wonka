"""The planned and merged profiles recorded in an issue's log.

Both profiles classify their file paths with one module rule and one
documentation rule, so their values compare directly.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from pathlib import Path

from wonka.git import GitHub, PullRequestFile
from wonka.plan import sections
from wonka.workspace import MergedProfile, PlannedProfile

# A repository path in backticks: segments of letters, digits, `_`, `-`, and
# `.`, joined by `/`; a lone `name.ext` is a path too. No spaces, `://`, `~`,
# `<`, `>`, or `*` may appear.
_PATH = re.compile(r"[A-Za-z0-9_\-.]+(?:/[A-Za-z0-9_\-.]+)*")
_TOKEN = re.compile(r"`([^`\n]+)`")
# A create verb in any form, naming a file the plan adds to the repository.
_CREATE = re.compile(r"\b(?:creat\w*|add(?:s|ed|ing)?|introduc\w*)\b", re.IGNORECASE)
# Where one clause of the plan gives way to the next.
_CLAUSE = re.compile(r"[.!?;:]\s+|\n+")


def modules(paths: Sequence[str]) -> list[str]:
    """Return the modules the paths lie in, sorted with no repeats.

    The source root is the single folder under `src/` when the paths show
    exactly one, else `src/` itself. A file's module is the folder directly
    under the source root it lies in, recorded as its path with a trailing
    slash; a file directly in the source root, or anywhere outside it, lies
    in no module.
    """
    segments = [path.split("/") for path in paths]
    packages = {parts[1] for parts in segments if parts[0] == "src" and len(parts) > 2}
    root = ["src", *packages] if len(packages) == 1 else ["src"]
    return sorted(
        {
            "/".join(parts[: len(root) + 1]) + "/"
            for parts in segments
            if parts[: len(root)] == root and len(parts) > len(root) + 1
        }
    )


def is_documentation(path: str) -> bool:
    """Whether a path is documentation: a Markdown file or one under `docs/`."""
    return path.endswith(".md") or "docs" in path.split("/")[:-1]


def planned_profile(plan: str, plan_sha256: str) -> PlannedProfile:
    """Describe the plan a run applies: its category, its steps, and its files.

    The files are read from the plan text by rule alone: a named file is a
    backticked repository path, and it counts as created when the clause
    naming it has a create verb before it. The same plan text always gives
    the same profile.
    """
    category = sections.category(plan)
    named, created = _plan_files(plan)
    return {
        "plan_sha256": plan_sha256,
        **category,
        "steps": len(sections.steps(plan)),
        "named": named,
        "created": created,
        "modules": modules(named),
        "documentation": any(map(is_documentation, named)),
    }


def merged_profile(files: Sequence[PullRequestFile]) -> MergedProfile:
    """Describe what a merged pull request changed, from GitHub's file list.

    `changed` holds every file, `added` those the pull request added, and the
    line counts are GitHub's own sums over all of its files.
    """
    changed = sorted({file.path for file in files})
    return {
        "changed": changed,
        "added": sorted({file.path for file in files if file.status == "added"}),
        "modules": modules(changed),
        "documentation": any(map(is_documentation, changed)),
        "additions": sum(file.additions for file in files),
        "deletions": sum(file.deletions for file in files),
    }


def read_merged_profile(
    github: GitHub, slug: str, number: int, root: Path
) -> MergedProfile | None:
    """Read a merged pull request's profile from its files on GitHub.

    A read that fails is printed to stderr and yields None, so the caller
    records nothing and a later call retries it.
    """
    try:
        files = github.pull_request_files(slug, number)
    except Exception as error:  # a failed read must not stop the caller
        print(
            f"{root}: could not read the merged pull request's files: "
            f"{error or type(error).__name__}",
            file=sys.stderr,
        )
        return None
    return merged_profile(files)


def _plan_files(plan: str) -> tuple[list[str], list[str]]:
    """The files the plan names and those it says it creates, sorted."""
    named: set[str] = set()
    created: set[str] = set()
    for match in _TOKEN.finditer(plan):
        path = match.group(1).strip()
        if not _is_path(path):
            continue
        named.add(path)
        clause = _CLAUSE.split(plan[: match.start()])[-1]
        if _CREATE.search(clause):
            created.add(path)
    return sorted(named), sorted(created)


def _is_path(token: str) -> bool:
    """Whether a backticked token names a file in the repository."""
    if not _PATH.fullmatch(token):
        return False
    segments = token.split("/")
    if any(not segment.strip(".") for segment in segments):
        return False
    return "/" in token or "." in segments[0]

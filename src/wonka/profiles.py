"""The planned and merged profiles recorded in an issue's log.

Both profiles classify their file paths with one module rule and one
documentation rule, so their values compare directly. The planned profile is
read from the plan text alone, so the same plan text always gives the same
profile.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from wonka.git import GitHub, PullRequestFile
from wonka.plan import sections
from wonka.workspace.issue import LOG_FILE, PLAN_FILE, REPORT_FILE
from wonka.workspace.lock import LOCK_FILE
from wonka.workspace.log import MergedProfile, PlannedProfile

# A repository file name in backticks: segments of letters, digits, `_`, `-`,
# and `.`, joined by `/`; no spaces, `://`, `~`, `<`, `>`, or `*` may appear.
_PATH = re.compile(r"[A-Za-z0-9_\-.]+(?:/[A-Za-z0-9_\-.]+)*")
_TOKEN = re.compile(r"`([^`\n]+)`")
# Where one clause of the plan gives way to the next.
_CLAUSE = re.compile(r"[.!?;:]\s+|\n+")
# A `(new` marker right after the name of a file the plan creates, also after
# the bold or italics that close around the name.
_NEW = re.compile(r"[*_]*\s*\(new\b", re.IGNORECASE)
# The forms of the verbs that name a file they create.
_CREATES = re.compile(r"(?:creat|introduc)\w*", re.IGNORECASE)
_ADDS = re.compile(r"add(?:s|ed|ing)?", re.IGNORECASE)
# The words that may stand between a create verb and the file it creates.
_FILLER = frozenset({"a", "an", "the", "new", "file", "files", "and", "or"})
# The file kinds a name may end in to name a repository file. A dotted name
# such as `cli.main` is a code name, `name.ext` a placeholder, and a domain
# such as `api.github.com` ends in no file kind.
_EXTENSIONS = re.compile(
    r"(?:bash|bat|c|cc|cfg|cjs|clj|cljs|cmake|cpp|cs|css|csv|cts|dart|el|ex|exs|"
    r"env|fish|gemspec|gif|go|h|hpp|htm|html|in|ini|ipynb|java|jpeg|jpg|js|jq|"
    r"json|kt|kts|less|lock|lua|m|md|mjs|mm|mts|php|pl|pm|png|proto|ps1|py|pyi|"
    r"r|rb|rs|rst|sass|scss|sh|sql|svelte|svg|swift|tex|tf|toml|ts|tsx|txt|vue|"
    r"xml|yaml|yml|zig)"
)
# The extensionless files a repository holds, such as `Makefile`.
_ARTIFACTS = frozenset(
    {
        "CODEOWNERS",
        "Dockerfile",
        "Gemfile",
        "Jenkinsfile",
        "Justfile",
        "LICENSE",
        "Makefile",
        "Procfile",
        "README",
        "Rakefile",
        "Vagrantfile",
    }
)
# Wonka's own files in an issue's folder are never repository files a plan
# changes.
_RUNTIME = frozenset({LOCK_FILE, LOG_FILE, PLAN_FILE, REPORT_FILE})


@dataclass(frozen=True)
class SizeLimits:
    """The largest change a size covers, tests left out.

    `max_changed_lines` counts the lines a pull request added and deleted,
    `max_files` the files it changed, and `max_modules` the source modules
    they lie in.
    """

    max_changed_lines: int
    max_files: int
    max_modules: int


# The limits each size covers, smallest first. A change over `M`'s limits is
# `L` up to `MAX_L_CHANGED_LINES` changed lines, and `XL` beyond.
SIZE_LIMITS = {
    "S": SizeLimits(max_changed_lines=99, max_files=3, max_modules=1),
    "M": SizeLimits(max_changed_lines=300, max_files=8, max_modules=2),
}
MAX_L_CHANGED_LINES = 800
# The folders that hold only tests.
_TEST_FOLDERS = frozenset({"test", "tests", "spec", "specs", "__tests__"})


def is_test(path: str) -> bool:
    """Whether a path is a test: one under a test folder or named as a test.

    A test folder is `test`, `tests`, `spec`, `specs`, or `__tests__`; a test's
    name starts with `test_` or ends its stem in `_test`, `_spec`, `Test`, or
    `Tests`, or holds `.test.` or `.spec.`, as in `app.test.ts`.
    """
    *folders, name = path.split("/")
    stem = name.split(".")[0]
    return (
        any(folder in _TEST_FOLDERS for folder in folders)
        or stem.startswith("test_")
        or stem.endswith(("_test", "_spec", "Test", "Tests"))
        or ".test." in name
        or ".spec." in name
    )


def measured_size(files: Sequence[PullRequestFile]) -> str:
    """The smallest size whose limits a pull request's change fits.

    Tests are left out of every measure, so a change is sized by the code,
    documentation, and other files it changes.
    """
    counted = [file for file in files if not is_test(file.path)]
    lines = sum(file.additions + file.deletions for file in counted)
    paths = [file.path for file in counted]
    for size, limits in SIZE_LIMITS.items():
        if (
            lines <= limits.max_changed_lines
            and len(paths) <= limits.max_files
            and len(modules(paths)) <= limits.max_modules
        ):
            return size
    return "L" if lines <= MAX_L_CHANGED_LINES else "XL"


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

    Everything comes from the plan text alone, so the same plan text always
    gives the same profile.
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
    """The files the plan names and those it says it creates, sorted.

    A bare file name the plan also names by a full path, such as `GUIDE.md`
    beside `docs/GUIDE.md`, is left out, so the file is listed once, by its
    path.
    """
    named: set[str] = set()
    created: set[str] = set()
    for match in _TOKEN.finditer(plan):
        name = match.group(1).strip()
        if not _names_file(name):
            continue
        named.add(name)
        clause = _CLAUSE.split(plan[: match.start()])[-1]
        if _creates(clause) or _NEW.match(plan[match.end() :]):
            created.add(name)
    bare = {name.rpartition("/")[2] for name in named if "/" in name}
    named -= bare
    return sorted(named), sorted(created & named)


def _names_file(token: str) -> bool:
    """Whether a backticked token names a file in the repository.

    A name ends in `stem.ext` with a familiar file kind, or is one of the
    extensionless artifacts such as `Makefile`, so code names, domains, and
    placeholders stay out, and so do Wonka's own runtime files.
    """
    if not _PATH.fullmatch(token):
        return False
    segments = token.split("/")
    if any(not segment.strip(".") for segment in segments):
        return False
    name = segments[-1]
    if "/" not in token and name in _RUNTIME:
        return False
    stem, dot, extension = name.rpartition(".")
    if not dot:
        return name in _ARTIFACTS
    return bool(stem) and _EXTENSIONS.fullmatch(extension.lower()) is not None


def _creates(clause: str) -> bool:
    """Whether the clause names its file as one the plan creates.

    A create verb counts when only articles and the like stand between it and
    the name, and `add` counts only when those words say the file is new:
    "add a field to `x.py`" changes a file that already exists.
    """
    words = [
        word.strip(".,;:!?()[]\"'").lower() for word in _TOKEN.sub(" ", clause).split()
    ]
    is_new = False
    while words and (not words[-1] or words[-1] in _FILLER):
        is_new = is_new or words[-1] == "new"
        words.pop()
    if not words:
        return False
    verb = words[-1]
    if _CREATES.fullmatch(verb):
        return True
    return is_new and bool(_ADDS.fullmatch(verb))

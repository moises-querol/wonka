"""Import the files of a workspace from before the store into its store.

Wonka once kept its state in files of the workspace; it now reads only its
store. Run this once by hand, while no Wonka command runs, so Wonka continues
from where it was:

    uv run python scripts/migrate_workspace.py [--workspace PATH] [--dry-run]

It reads the files as that Wonka wrote them and never changes or deletes one.
What the store holds already is kept and not imported again, so a second run
imports nothing.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date
from functools import partial
from pathlib import Path
from typing import get_args

from wonka.git import GITHUB_COM, GitHubHost, IssueReference
from wonka.lessons import lesson_lines, rule_words
from wonka.settings import github_host, workspace_root
from wonka.store import Lesson, Outage, Store, open_store
from wonka.workspace.log import LOG_VERSION, LessonKind

# What the script imports, as its counts name them, in the order printed.
COUNTED = (
    "logs",
    "plans",
    "lessons",
    "archived lessons",
    "baselines",
    "budgets",
    "outages",
)
# The report an issue's folder kept, which the store has no place for.
REPORT_FILE = "report.md"
LESSONS_FOLDER = "lessons"
BASELINE_FILE = "baseline"
BUDGET_FILE = "budget.json"
OUTAGE_FILE = "out_of_credit.json"
# The folder of issue locks the store keeps in the workspace, beside the owners.
_STORE_FOLDERS = {"locks"}
_KINDS: tuple[LessonKind, ...] = get_args(LessonKind)


class _UnreadableError(ValueError):
    """A file this script cannot import, with the reason as its message."""


def _text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise _UnreadableError(f"cannot be read: {error}") from None


def _json(path: Path) -> object:
    try:
        return json.loads(_text(path))
    except json.JSONDecodeError as error:
        raise _UnreadableError(f"is not valid JSON: {error}") from None


def read_log(path: Path) -> dict[str, object]:
    """An issue's log as Wonka read it before the store, or why it cannot be."""
    log = _json(path)
    if not isinstance(log, dict):
        raise _UnreadableError("does not contain a JSON object")
    if log.get("version") != LOG_VERSION:
        raise _UnreadableError(
            f"has log version {log.get('version')}; "
            f"this Wonka reads version {LOG_VERSION}"
        )
    return log


def read_budget(path: Path) -> tuple[date, int]:
    """The UTC day of a budget file and the tokens spent on it."""
    budget = _json(path)
    if not isinstance(budget, dict):
        raise _UnreadableError("does not contain a JSON object")
    day, tokens = budget.get("day"), budget.get("tokens")
    if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens < 0:
        raise _UnreadableError(f"has no count of tokens: {tokens!r}")
    try:
        return date.fromisoformat(str(day)), tokens
    except ValueError:
        raise _UnreadableError(f"has no ISO 8601 day: {day!r}") from None


def read_outage(path: Path) -> Outage:
    outage = _json(path)
    if not isinstance(outage, dict):
        raise _UnreadableError("does not contain a JSON object")
    model, since = outage.get("model"), outage.get("since")
    if not isinstance(model, str) or not isinstance(since, str):
        raise _UnreadableError("does not name a model and since when")
    return Outage(model, since, "out_of_credit")


def _issues_first(path: Path) -> tuple[bool, int, str]:
    """Order issue folders by number, before a repository's other entries."""
    number = path.name.isdigit()
    return (not number, int(path.name) if number else 0, path.name)


def _new(lessons: Sequence[Lesson]) -> Callable[[list[Lesson]], list[Lesson]]:
    """Choose the lessons the store does not hold yet: those whose words,
    without their source, no other lesson has, as `Lessons.add` judges them."""

    def choose(existing: list[Lesson]) -> list[Lesson]:
        known = {rule_words(lesson.text) for lesson in existing}
        chosen: list[Lesson] = []
        for lesson in lessons:
            if (words := rule_words(lesson.text)) not in known:
                known.add(words)
                chosen.append(lesson)
        return chosen

    return choose


@dataclass
class WorkspaceImport:
    """One import of a workspace's files into `store`.

    `store` is None for a dry run on a workspace with no store yet, which
    then reads as empty. A dry run reads the store and never writes to it.
    `host` is the GitHub host of the workspace's repositories, which a
    lesson's source issue is on.
    """

    store: Store | None
    dry_run: bool
    host: GitHubHost = GITHUB_COM
    counts: Counter[str] = field(default_factory=Counter)
    skipped: list[tuple[Path, str]] = field(default_factory=list)
    failed: list[tuple[Path, str]] = field(default_factory=list)

    def _writer(self) -> Store | None:
        return None if self.dry_run else self.store

    def run(self, workspace: Path) -> None:
        """Import every file of the workspace that the store does not hold."""
        for owner in sorted(workspace.iterdir()):
            if owner.is_symlink():
                self.skipped.append((owner, "is a symbolic link, not followed"))
            elif owner.is_dir() and owner.name not in _STORE_FOLDERS:
                self._owner(owner)
        outage = workspace / OUTAGE_FILE
        if outage.is_file():
            self._attempt(outage, partial(self._outage, outage))

    def _attempt(self, path: Path, step: Callable[[], None]) -> None:
        """Run one file's import; a file that cannot be imported is noted."""
        try:
            step()
        except _UnreadableError as error:
            self.failed.append((path, str(error)))

    def _owner(self, owner: Path) -> None:
        for repository in sorted(owner.iterdir()):
            if repository.is_symlink():
                self.skipped.append((repository, "is a symbolic link, not followed"))
            elif repository.name == LESSONS_FOLDER:
                # Wonka never took an owner's `lessons` folder for a repository.
                self.skipped.append((repository, "is not in a repository's folder"))
            elif repository.is_dir():
                self._repository(f"{owner.name}/{repository.name}", repository)
            else:
                self.skipped.append((repository, "is not a repository's folder"))

    def _repository(self, slug: str, folder: Path) -> None:
        for path in sorted(folder.iterdir(), key=_issues_first):
            if path.is_symlink():
                self.skipped.append((path, "is a symbolic link, not followed"))
            elif path.name.isdigit() and path.is_dir():
                issue = IssueReference.from_slug(slug, int(path.name), self.host)
                self._issue(issue, path)
            elif path.name == LESSONS_FOLDER and path.is_dir():
                self._lessons_folder(slug, path)
            elif path.name == BASELINE_FILE and path.is_file():
                self._attempt(path, partial(self._baseline, slug, path))
            elif path.name == BUDGET_FILE and path.is_file():
                self._attempt(path, partial(self._budget, slug, path))
            elif path.is_dir() and path.name.startswith("."):
                # The sandbox's caches, such as .uv-cache, beside the issues.
                self.skipped.append((path, "is a shared cache, which holds no state"))
            elif path.is_dir():
                self.failed.append((path, "is not an issue's folder"))
            elif path.suffix != ".lock":
                # A lock file holds no state.
                self.skipped.append((path, "holds nothing Wonka kept"))

    def _import(
        self,
        path: Path,
        counted: str,
        held: Callable[[Store], bool],
        save: Callable[[Store], None],
        reason: str,
    ) -> None:
        """Save one file's state unless the store `held` it already."""
        if self.store is not None and held(self.store):
            self.skipped.append((path, reason))
            return
        if (writer := self._writer()) is not None:
            save(writer)
        self.counts[counted] += 1

    def _issue(self, issue: IssueReference, folder: Path) -> None:
        """Import the log and plan of an issue's folder, each on its own.

        The clones and the lock beside them hold no state, and the store keeps
        no report.
        """
        steps = {"log.json": self._log, "plan.md": self._plan}
        for name, step in steps.items():
            path = folder / name
            if path.is_file():
                self._attempt(path, partial(step, issue, path))
        if (report := folder / REPORT_FILE).is_file():
            self.skipped.append(
                (report, "the store keeps no report; the log holds each round's report")
            )

    def _log(self, issue: IssueReference, path: Path) -> None:
        log = read_log(path)
        self._import(
            path,
            "logs",
            lambda store: store.log(issue) is not None,
            lambda store: store.save_log(issue, log),
            "the store holds the issue's log",
        )

    def _plan(self, issue: IssueReference, path: Path) -> None:
        plan = _text(path)
        self._import(
            path,
            "plans",
            lambda store: store.plan(issue) is not None,
            lambda store: store.save_plan(issue, plan),
            "the store holds the issue's plan",
        )

    def _lessons_folder(self, slug: str, folder: Path) -> None:
        files: dict[str, tuple[LessonKind, bool]] = {}
        for kind in _KINDS:
            files[f"{kind}.md"] = (kind, False)
            files[f"{kind}.archive.md"] = (kind, True)
        for path in sorted(folder.iterdir()):
            if path.name in files and path.is_file() and not path.is_symlink():
                kind, archived = files[path.name]
                self._attempt(path, partial(self._lessons, slug, kind, path, archived))
            else:
                self.skipped.append((path, "is not a lessons file"))

    def _lessons(self, slug: str, kind: LessonKind, path: Path, archived: bool) -> None:
        """Import a file's lessons that the store does not hold, each with the
        source its line names: a learned one's issue, a compilation, or none
        for a person's lesson."""
        lessons = lesson_lines(_text(path), slug, self.host)
        choose = _new(lessons)
        writer = self._writer()
        if writer is not None:
            add = writer.add_archived_lessons if archived else writer.add_lessons
            added = add(slug, kind, choose)
        elif self.store is None:
            added = choose([])
        elif archived:
            added = choose(self.store.archived_lessons(slug, kind))
        else:
            added = choose(self.store.lessons(slug, kind))
        if lessons and not added:
            self.skipped.append((path, "the store holds its lessons"))
        self.counts["archived lessons" if archived else "lessons"] += len(added)

    def _baseline(self, slug: str, path: Path) -> None:
        tree = _text(path).strip()
        if not tree:
            raise _UnreadableError("names no tree")
        self._import(
            path,
            "baselines",
            lambda store: store.baseline(slug) is not None,
            lambda store: store.save_baseline(slug, tree),
            "the store holds the repository's baseline",
        )

    def _budget(self, slug: str, path: Path) -> None:
        day, tokens = read_budget(path)
        if tokens == 0:
            self.skipped.append((path, "counts no tokens"))
            return
        # Adding the tokens of a day the store counts would count some twice.
        self._import(
            path,
            "budgets",
            lambda store: store.daily_tokens(slug, day) > 0,
            lambda store: store.add_daily_tokens(slug, day, tokens),
            f"the store holds the tokens of {day}",
        )

    def _outage(self, path: Path) -> None:
        outage = read_outage(path)
        self._import(
            path,
            "outages",
            lambda store: any(held.model == outage.model for held in store.outages()),
            lambda store: store.record_outage(outage),
            f"the store holds an outage of {outage.model}",
        )

    def summary(self) -> str:
        verb = "Would import" if self.dry_run else "Imported"
        counts = ", ".join(f"{self.counts[name]} {name}" for name in COUNTED)
        return f"{verb} {counts}."


def migrate(
    workspace: Path, host: GitHubHost = GITHUB_COM, *, dry_run: bool = False
) -> WorkspaceImport:
    """Import the workspace's files into its store, whose repositories are on
    `host`; a dry run writes nothing.

    A dry run on a workspace without a store creates none.
    """
    store = open_store(workspace, host)
    held = store if store.exists() or not dry_run else None
    result = WorkspaceImport(held, dry_run, host)
    result.run(workspace)
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Import the files of a workspace from before the store "
        "into its store, once."
    )
    parser.add_argument(
        "--workspace",
        type=Path,
        help="the workspace folder; by default the one Wonka uses",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would be imported and write nothing",
    )
    arguments = parser.parse_args(argv)
    workspace: Path = arguments.workspace or workspace_root()
    if not workspace.is_dir():
        print(f"No workspace folder at {workspace}.", file=sys.stderr)
        return 1
    result = migrate(workspace, github_host(), dry_run=arguments.dry_run)
    for path, reason in result.skipped:
        print(f"Skipped {path}: {reason}.")
    for path, reason in result.failed:
        print(f"Could not import {path}: {reason}.", file=sys.stderr)
    print(result.summary())
    return 1 if result.failed else 0


if __name__ == "__main__":
    sys.exit(main())

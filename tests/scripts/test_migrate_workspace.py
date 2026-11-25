from __future__ import annotations

import importlib.util
import json
import sys
from datetime import date
from pathlib import Path

import pytest

from wonka.git import IssueReference
from wonka.lessons import MAX_LESSONS, Lessons
from wonka.store import Outage, Store, open_store
from wonka.workspace.log import LOG_VERSION

_SCRIPT = Path(__file__).parents[2] / "scripts" / "migrate_workspace.py"
_spec = importlib.util.spec_from_file_location("migrate_workspace", _SCRIPT)
assert _spec is not None
assert _spec.loader is not None
migrate_workspace = importlib.util.module_from_spec(_spec)
# Dataclasses look their module up by name while the script runs.
sys.modules[_spec.name] = migrate_workspace
_spec.loader.exec_module(migrate_workspace)

SLUG = "acme/widgets"
ISSUE = IssueReference("acme", "widgets", 7)
OTHER_ISSUE = IssueReference("acme", "widgets", 12)
GADGETS_ISSUE = IssueReference("acme", "gadgets", 3)
DAY = date(2026, 11, 20)
LOG = {
    "version": LOG_VERSION,
    "issue": {"number": 7, "title": "Add a widget"},
    "repository": SLUG,
    "status": "pr_open",
    "pull_request": {"number": 41, "url": "https://github.com/acme/widgets/pull/41"},
    "runs": [],
}
PERSON_LESSON = "- Always run the linter before committing."
LEARNED_LESSON = "- Never push to main. (#7)"
COMPILED_LESSON = "- Always keep functions short. (compiled)"
REVIEW_LESSON = "- Always read the whole diff. (acme/gadgets#3)"
ARCHIVED_LESSONS = ["- Always write short functions. (#2)", "- Never nest deeply. (#5)"]
OUTAGE = Outage("anthropic:claude", "2026-11-19T08:00:00+00:00")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A workspace of a Wonka before the store, with every kind of file."""
    root = tmp_path / "workspace"
    issue = root / "acme" / "widgets" / "7"
    _write(issue / "log.json", json.dumps(LOG, indent=2) + "\n")
    _write(issue / "plan.md", "# Plan\n\nAdd the widget.\n")
    _write(issue / "report.md", "Added the widget.\n")
    _write(issue / "run.lock", "4242")
    _write(issue / "repo" / "README.md", "A clone, which holds no state.\n")
    _write(root / "acme" / "widgets" / "12" / "plan.md", "# Plan\n\nAnother.\n")
    _write(root / "acme" / "gadgets" / "3" / "report.md", "Fixed the gadget.\n")
    lessons = root / "acme" / "widgets" / "lessons"
    _write(
        lessons / "implement.md",
        f"# Lessons\n\n{PERSON_LESSON}\n{LEARNED_LESSON}\n{COMPILED_LESSON}",
    )
    _write(lessons / "review.md", f"{REVIEW_LESSON}\n")
    _write(
        lessons / "implement.archive.md", "".join(f"{x}\n" for x in ARCHIVED_LESSONS)
    )
    _write(root / "acme" / "widgets" / "baseline", "0123abcd\n")
    _write(
        root / "acme" / "widgets" / "budget.json",
        json.dumps({"day": DAY.isoformat(), "tokens": 1500}),
    )
    _write(root / "acme" / "widgets" / "budget.lock", "")
    _write(
        root / "out_of_credit.json",
        json.dumps({"model": OUTAGE.model, "since": OUTAGE.since}),
    )
    return root


def _run(workspace: Path, *arguments: str) -> int:
    return migrate_workspace.main(["--workspace", str(workspace), *arguments])


def _state(store: Store) -> dict[str, object]:
    """Everything the store returns for the sample workspace."""
    issues = (ISSUE, OTHER_ISSUE, GADGETS_ISSUE)
    return {
        "issues": store.issues(),
        "logs": [store.log(issue) for issue in issues],
        "plans": [store.plan(issue) for issue in issues],
        "reports": [store.report(issue) for issue in issues],
        "lessons": [store.lessons(SLUG, kind) for kind in ("implement", "review")],
        "archived": [
            store.archived_lessons(SLUG, kind) for kind in ("implement", "review")
        ],
        "baseline": store.baseline(SLUG),
        "budget": store.daily_tokens(SLUG, DAY),
        "outage": store.outage(),
    }


def _files(workspace: Path) -> dict[Path, bytes]:
    """The workspace's files, before any store was created in it."""
    return {path: path.read_bytes() for path in workspace.rglob("*") if path.is_file()}


def test_one_run_imports_every_kind_of_file(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(workspace) == 0

    store = open_store(workspace)
    assert store.issues() == [("acme/gadgets", 3), (SLUG, 7), (SLUG, 12)]
    assert store.log(ISSUE) == LOG
    assert store.plan(ISSUE) == "# Plan\n\nAdd the widget.\n"
    assert store.report(ISSUE) == "Added the widget.\n"
    assert store.plan(OTHER_ISSUE) == "# Plan\n\nAnother.\n"
    assert store.log(OTHER_ISSUE) is None
    assert store.report(GADGETS_ISSUE) == "Fixed the gadget.\n"
    assert store.lessons(SLUG, "implement") == [
        PERSON_LESSON,
        LEARNED_LESSON,
        COMPILED_LESSON,
    ]
    assert store.lessons(SLUG, "review") == [REVIEW_LESSON]
    assert store.archived_lessons(SLUG, "implement") == ARCHIVED_LESSONS
    assert store.archived_lessons(SLUG, "review") == []
    assert store.baseline(SLUG) == "0123abcd"
    assert store.daily_tokens(SLUG, DAY) == 1500
    assert store.outage() == OUTAGE
    assert capsys.readouterr().out.splitlines()[-1] == (
        "Imported 1 logs, 2 plans, 2 reports, 4 lessons, 2 archived lessons, "
        "1 baselines, 1 budgets, 1 outages."
    )


def test_a_persons_lesson_is_still_one_after_the_import(tmp_path: Path) -> None:
    learned = [f"- Always do step {number}. (#{number})" for number in range(37)]
    lessons = [PERSON_LESSON, *learned]
    assert len(lessons) + 3 > MAX_LESSONS
    _write(
        tmp_path / "acme" / "widgets" / "lessons" / "implement.md",
        "".join(f"{lesson}\n" for lesson in lessons),
    )

    assert _run(tmp_path) == 0

    compilation = Lessons(open_store(tmp_path), SLUG).compilation("implement")
    assert compilation is not None
    assert PERSON_LESSON in compilation.kept
    assert PERSON_LESSON not in compilation.lessons
    assert compilation.lessons == learned[: len(compilation.lessons)]


def test_a_second_run_imports_nothing_and_changes_nothing(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = _files(workspace)
    assert _run(workspace) == 0
    store = open_store(workspace)
    state = _state(store)
    capsys.readouterr()

    assert _run(workspace) == 0

    assert _state(store) == state
    assert {path: path.read_bytes() for path in files} == files
    output = capsys.readouterr().out
    assert output.splitlines()[-1] == (
        "Imported 0 logs, 0 plans, 0 reports, 0 lessons, 0 archived lessons, "
        "0 baselines, 0 budgets, 0 outages."
    )
    assert f"Skipped {workspace / 'acme/widgets/7/log.json'}: " in output


def test_a_dry_run_writes_nothing_and_counts_what_a_run_imports(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(workspace, "--dry-run") == 0
    dry = capsys.readouterr().out.splitlines()[-1]

    assert not open_store(workspace).exists()
    assert _run(workspace) == 0
    real = capsys.readouterr().out.splitlines()[-1]
    assert dry == real.replace("Imported", "Would import", 1)


def test_a_dry_run_leaves_a_store_as_it_is(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = open_store(workspace)
    store.save_plan(ISSUE, "A newer plan.\n")
    store.add_lessons(SLUG, "implement", lambda _: [LEARNED_LESSON])
    state = _state(store)

    assert _run(workspace, "--dry-run") == 0

    assert _state(store) == state
    assert capsys.readouterr().out.splitlines()[-1] == (
        "Would import 1 logs, 1 plans, 2 reports, 3 lessons, 2 archived lessons, "
        "1 baselines, 1 budgets, 1 outages."
    )


def test_what_the_store_holds_already_is_kept_and_not_counted_twice(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = open_store(workspace)
    store.save_plan(ISSUE, "A newer plan.\n")
    store.add_daily_tokens(SLUG, DAY, 200)
    store.record_outage(Outage("openai:gpt", "2026-11-21T09:00:00+00:00"))

    assert _run(workspace) == 0

    assert store.plan(ISSUE) == "A newer plan.\n"
    assert store.log(ISSUE) == LOG
    assert store.daily_tokens(SLUG, DAY) == 200
    assert store.outage() == Outage("openai:gpt", "2026-11-21T09:00:00+00:00")
    output = capsys.readouterr().out
    assert (
        f"Skipped {workspace / 'acme/widgets/7/plan.md'}: "
        "the store holds the issue's plan." in output
    )
    assert (
        f"Skipped {workspace / 'acme/widgets/budget.json'}: "
        f"the store holds the tokens of {DAY}." in output
    )


def test_files_that_cannot_be_imported_are_named_and_the_others_imported(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    widgets = workspace / "acme" / "widgets"
    _write(widgets / "8" / "log.json", "{not json")
    _write(widgets / "9" / "log.json", json.dumps({**LOG, "version": 99}))
    _write(widgets / "9" / "plan.md", "The plan of 9.\n")
    _write(widgets / "notes" / "todo.md", "Not an issue.\n")
    _write(workspace / "acme" / "gadgets" / "budget.json", "[]")

    assert _run(workspace) == 1

    store = open_store(workspace)
    assert store.log(ISSUE) == LOG
    assert store.log(IssueReference("acme", "widgets", 9)) is None
    assert store.plan(IssueReference("acme", "widgets", 9)) == "The plan of 9.\n"
    errors = capsys.readouterr().err.splitlines()
    broken_json = f"Could not import {widgets / '8' / 'log.json'}: is not valid JSON: "
    assert [line for line in errors if not line.startswith(broken_json)] == [
        f"Could not import {workspace / 'acme/gadgets/budget.json'}: "
        "does not contain a JSON object.",
        f"Could not import {widgets / '9' / 'log.json'}: has log version 99; "
        f"this Wonka reads version {LOG_VERSION}.",
        f"Could not import {widgets / 'notes'}: is not an issue's folder.",
    ]
    assert len(errors) == 4


def test_a_missing_workspace_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path / "missing") == 1
    assert "No workspace folder at" in capsys.readouterr().err


def test_the_shared_caches_of_a_repository_are_skipped(
    workspace: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    widgets = workspace / "acme" / "widgets"
    for cache in (".uv-cache", ".go-cache", ".npm-cache", ".cargo-cache"):
        _write(widgets / cache / "entry", "cached\n")

    assert _run(workspace) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    for cache in (".uv-cache", ".go-cache", ".npm-cache", ".cargo-cache"):
        assert (
            f"Skipped {widgets / cache}: is a shared cache, which holds no state."
            in captured.out.splitlines()
        )

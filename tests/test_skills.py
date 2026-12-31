"""The agent skills under `skills/` and the script that installs them."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

import pytest

from wonka import cli
from wonka.apply.issues import FILED_MARKER
from wonka.apply.notice import NOTICE_END, NOTICE_START
from wonka.config import GitHubSettings
from wonka.plan.sections import FOR_A_PERSON
from wonka.skills import frontmatter
from wonka.work.commands import HELP
from wonka.work.status import STATUS_MARKER
from wonka.workspace.log import Criterion

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "skills"
GUIDE = ROOT / "docs" / "guide"
INSTALL = SKILLS / "install.sh"
CREATE_ISSUES = SKILLS / "plan-to-issues" / "scripts" / "create_issues.py"
MARKER = ".installed-by-wonka"
MANAGE = "manage-wonka"
REVIEW = "review-wonka-pr"
# The fewest `wonka ...` calls a skill that reaches Wonka writes.
MIN_WONKA_CALLS = {MANAGE: 6, REVIEW: 1}
# The `/wonka` commands each skill posts, and status labels it must name.
SLASH_COMMANDS = {
    MANAGE: {"/wonka plan", "/wonka apply", "/wonka cancel"},
    REVIEW: {"/wonka plan"},
}
LABELS = {
    MANAGE: {"wk-stuck", "wk-planned", "wk-base-broken", "wk-cancelled"},
    REVIEW: {"wk-size-*"},
}
# The Agent Skills format (https://agentskills.io/specification).
NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
MAX_NAME_CHARS = 64
MAX_DESCRIPTION_CHARS = 1024
FIELDS = {
    "name",
    "description",
    "license",
    "compatibility",
    "metadata",
    "allowed-tools",
}


def _skills() -> list[Path]:
    return sorted(path.parent for path in SKILLS.glob("*/SKILL.md"))


def _skill_text(skill: Path) -> str:
    return (skill / "SKILL.md").read_text(encoding="utf-8")


def _install(*targets: Path) -> list[str]:
    arguments = [part for target in targets for part in ("--target", str(target))]
    result = subprocess.run(
        ["sh", str(INSTALL), *arguments],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.splitlines()


def test_wonka_ships_skills() -> None:
    assert [skill.name for skill in _skills()] == [
        "manage-wonka",
        "new-project",
        "open-issue",
        "plan-to-issues",
        "review-wonka-pr",
    ]


def test_new_project_checks_the_owner_and_hands_over_to_plan_to_issues() -> None:
    text = _skill_text(SKILLS / "new-project")

    for command in (
        "gh api user/memberships/orgs",
        "members_can_create_repositories",
        "gh api orgs/<org>/installations",
        "gh repo create <org>/<name>",
        "gh label create wonka",
        "gh label create question",
    ):
        assert command in text
    assert "Never\n  fall back to the user's personal account" in text
    assert "create nothing yet" in text
    assert "`plan-to-issues`" in text
    assert "first milestone needs no `build:`" in text
    assert "## Without a shell or a logged-in `gh`" in text


def test_plan_to_issues_covers_the_visual_surface() -> None:
    text = _skill_text(SKILLS / "plan-to-issues")

    for wording in (
        "visual surface",
        "Look and feel",
        "design foundation",
        "visual polish",
    ):
        assert wording in text, wording
    for example in (
        "web, mobile or desktop app",
        "game or 3D scene",
        "charts",
        "HTML emails",
        "PDFs",
        "terminal interface",
        "API",
        "library",
        "worker",
    ):
        assert example in text, example
    assert "Visual design comes last" not in text


def _subcommands() -> dict[str, argparse.ArgumentParser]:
    parser = cli._parser("")
    return next(
        action.choices
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    )


def _wonka_calls(text: str) -> list[str]:
    """Every `wonka ...` the text writes in code: inline spans and block lines."""
    spans = re.findall(r"`([^`\n]+)`", text)
    lines = [line.strip() for line in text.splitlines()]
    return [call for call in (*spans, *lines) if re.match(r"wonka [a-z]", call)]


def _guide_section(heading: str) -> str:
    """Return a section of the guide by its heading, whichever page holds it."""
    for page in sorted(GUIDE.glob("*.md")):
        text = page.read_text(encoding="utf-8")
        found = re.search(rf"^#+ {re.escape(heading)}$", text, re.MULTILINE)
        if found:
            return text[found.start() :].split("\n#", 1)[0]
    raise AssertionError(heading)


@pytest.mark.parametrize("name", [MANAGE, REVIEW])
def test_skill_names_only_commands_and_options_wonka_has(name: str) -> None:
    subcommands = _subcommands()
    calls = _wonka_calls(_skill_text(SKILLS / name))

    assert len(calls) >= MIN_WONKA_CALLS[name]
    for call in calls:
        words = call.split()
        assert words[1] in subcommands, call
        options = subcommands[words[1]]._option_string_actions
        for word in words[2:]:
            if word.startswith("--"):
                assert word in options, call


@pytest.mark.parametrize("name", [MANAGE, REVIEW])
def test_skill_names_only_real_slash_commands_and_labels(name: str) -> None:
    text = _skill_text(SKILLS / name)
    labels = _guide_section("Status labels")

    commands = set(re.findall(r"/wonka [a-z]+", text))
    assert commands == SLASH_COMMANDS[name]
    for command in commands:
        assert f"`{command}" in HELP, command
    named = set(re.findall(r"`(wk-[a-zA-Z-]+\*?)`", text))
    assert named >= LABELS[name]
    for label in named:
        assert f"`{label.removesuffix('*')}" in labels, label


def test_manage_wonka_finds_wonka_by_its_markers_and_defaults() -> None:
    text = _skill_text(SKILLS / "manage-wonka")
    defaults = GitHubSettings()

    assert STATUS_MARKER in text
    assert FILED_MARKER in text
    assert f'startswith("{defaults.branch_prefix}")' in text
    assert f"--add-label {defaults.label}" in text
    assert f"`{defaults.status_label_prefix}`" in text
    assert "WONKA_COMMAND" in text
    assert "wait for the user's approval before each one" in text


def test_review_wonka_pr_reads_what_wonka_writes_and_asks_before_posting() -> None:
    text = _skill_text(SKILLS / REVIEW)
    defaults = GitHubSettings()

    assert f'startswith("{defaults.branch_prefix}")' in text
    assert NOTICE_START in text
    assert NOTICE_END in text
    assert f"`{FOR_A_PERSON}`" in text
    assert "`Closes #<n>`" in text
    for field in Criterion.__annotations__:
        assert f".{field}" in text, field
    assert "WONKA_COMMAND" in text
    assert "wait for the user's approval before each one" in text
    assert "trusted_associations" in text


def test_review_wonka_pr_merges_only_when_every_condition_holds() -> None:
    text = _skill_text(SKILLS / REVIEW)

    for refusal in (
        "it is a draft",
        "a check failed",
        "a check is still pending",
        "GitHub reports it not mergeable",
        "a `## For a person` step the user has not confirmed",
    ):
        assert refusal in text, refusal
    assert "--squash --match-head-commit" in text
    assert "mergeQueue(branch: $branch)" in text
    assert "--admin" not in text
    assert "--auto" not in text


@pytest.mark.parametrize("skill", _skills(), ids=lambda skill: skill.name)
def test_each_skill_follows_the_agent_skills_format(skill: Path) -> None:
    fields = frontmatter(_skill_text(skill))

    assert set(fields) <= FIELDS
    assert fields["name"] == skill.name
    assert NAME.match(fields["name"])
    assert len(fields["name"]) <= MAX_NAME_CHARS
    assert 0 < len(fields["description"]) <= MAX_DESCRIPTION_CHARS


@pytest.mark.parametrize("skill", _skills(), ids=lambda skill: skill.name)
def test_each_skill_ends_its_report_with_a_table_and_a_next_step(skill: Path) -> None:
    text = _skill_text(skill)

    assert "**Suggested next step**" in text
    if skill.name == "open-issue":  # one issue needs no table
        assert "list them in a table" in text
    else:
        assert re.search(r"^ *\| --- \| --- \|", text, re.MULTILINE)


def test_skills_are_installed_into_every_target_with_a_marker(tmp_path: Path) -> None:
    first, second = tmp_path / "a folder", tmp_path / "other"

    lines = _install(first, second)

    assert lines == [
        f"installed: {target}/{skill.name}"
        for target in (first, second)
        for skill in _skills()
    ]
    for target in (first, second):
        installed = target / "open-issue"
        assert (installed / "SKILL.md").read_bytes() == (
            SKILLS / "open-issue" / "SKILL.md"
        ).read_bytes()
        assert (installed / MARKER).is_file()


def test_installing_again_updates_the_skills_it_installed(tmp_path: Path) -> None:
    _install(tmp_path)
    (tmp_path / "open-issue" / "SKILL.md").write_text("old", encoding="utf-8")

    assert f"updated: {tmp_path}/open-issue" in _install(tmp_path)
    assert (tmp_path / "open-issue" / "SKILL.md").read_text(encoding="utf-8") != "old"


def test_a_folder_wonka_did_not_install_is_left_alone(tmp_path: Path) -> None:
    own = tmp_path / "open-issue"
    own.mkdir()
    (own / "SKILL.md").write_text("mine", encoding="utf-8")

    assert f"left alone: {own}, which Wonka did not install" in _install(tmp_path)
    assert (own / "SKILL.md").read_text(encoding="utf-8") == "mine"
    assert not (own / MARKER).exists()


def test_a_skill_wonka_no_longer_ships_is_removed(tmp_path: Path) -> None:
    retired = tmp_path / "retired"
    retired.mkdir()
    (retired / MARKER).touch()
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()

    lines = _install(tmp_path)

    assert f"removed: {retired}, which Wonka no longer ships" in lines
    assert not retired.exists()
    assert unrelated.is_dir()


def test_an_unknown_option_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "skills"
    result = subprocess.run(
        ["sh", str(INSTALL), "--into", str(target)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "Unknown option: --into" in result.stderr
    assert not target.exists()


def test_without_a_target_the_skills_go_to_the_shared_and_claude_folders() -> None:
    home = Path.home()

    assert _install() == [
        f"installed: {home}/{folder}/{skill.name}"
        for folder in (".agents/skills", ".claude/skills")
        for skill in _skills()
    ]


def _check_plan(tmp_path: Path, issues: list[dict]) -> subprocess.CompletedProcess:
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            {
                "repo": "owner/name",
                "milestones": [{"title": "MVP 1", "description": "Done when..."}],
                "issues": issues,
            }
        ),
        encoding="utf-8",
    )
    return subprocess.run(
        ["python3", "-I", str(CREATE_ISSUES), str(plan)],
        capture_output=True,
        text=True,
        check=False,
    )


def _issue(key: str, *deps: str, title: str = "feat: add it") -> dict:
    return {
        "key": key,
        "milestone": "MVP 1",
        "title": title,
        "deps": list(deps),
        "body": "## Goal",
    }


def test_a_valid_plan_is_only_checked_without_create(tmp_path: Path) -> None:
    result = _check_plan(tmp_path, [_issue("db"), _issue("api", "db")])

    assert result.returncode == 0
    assert result.stdout == "OK: 2 issues, 1 links, no cycles\n"
    assert not (tmp_path / "plan.state.json").exists()


@pytest.mark.parametrize(
    ("issues", "error"),
    [
        (
            [_issue("api", "db"), _issue("db")],
            "api: dependency db must be defined earlier",
        ),
        ([_issue("db"), _issue("db")], "duplicate key db"),
        ([_issue("db", title="x" * 101)], "db: title over 100 characters"),
        ([{**_issue("db"), "milestone": "MVP 9"}], "db: unknown milestone"),
    ],
)
def test_an_invalid_plan_is_refused(
    tmp_path: Path, issues: list[dict], error: str
) -> None:
    result = _check_plan(tmp_path, issues)

    assert result.returncode == 1
    assert result.stderr == f"Invalid plan: {error}\n"

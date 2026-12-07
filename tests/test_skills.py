"""The agent skills under `skills/` and the script that installs them."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from wonka.skills import frontmatter

SKILLS = Path(__file__).resolve().parent.parent / "skills"
INSTALL = SKILLS / "install.sh"
CREATE_ISSUES = SKILLS / "plan-to-issues" / "scripts" / "create_issues.py"
MARKER = ".installed-by-wonka"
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
        "new-project",
        "open-issue",
        "plan-to-issues",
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


@pytest.mark.parametrize("skill", _skills(), ids=lambda skill: skill.name)
def test_each_skill_follows_the_agent_skills_format(skill: Path) -> None:
    fields = frontmatter(_skill_text(skill))

    assert set(fields) <= FIELDS
    assert fields["name"] == skill.name
    assert NAME.match(fields["name"])
    assert len(fields["name"]) <= MAX_NAME_CHARS
    assert 0 < len(fields["description"]) <= MAX_DESCRIPTION_CHARS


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

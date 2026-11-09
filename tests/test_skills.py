"""The agent skills under `skills/` and the script that installs them."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parent.parent / "skills"
INSTALL = SKILLS / "install.sh"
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


def _frontmatter(text: str) -> dict[str, str]:
    """Read the top-level `key: value` lines of a SKILL.md front matter."""
    assert text.startswith("---\n"), "SKILL.md must start with front matter"
    block = text[4 : text.index("\n---\n", 4)]
    fields: dict[str, str] = {}
    for line in block.splitlines():
        if line and not line.startswith(" "):
            key, _, value = line.partition(":")
            fields[key.strip()] = value.strip()
    return fields


def _skills() -> list[Path]:
    return sorted(path.parent for path in SKILLS.glob("*/SKILL.md"))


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
    assert [skill.name for skill in _skills()] == ["open-issue"]


@pytest.mark.parametrize("skill", _skills(), ids=lambda skill: skill.name)
def test_each_skill_follows_the_agent_skills_format(skill: Path) -> None:
    fields = _frontmatter((skill / "SKILL.md").read_text(encoding="utf-8"))

    assert set(fields) <= FIELDS
    assert fields["name"] == skill.name
    assert NAME.match(fields["name"])
    assert len(fields["name"]) <= MAX_NAME_CHARS
    assert 0 < len(fields["description"]) <= MAX_DESCRIPTION_CHARS


def test_skills_are_installed_into_every_target_with_a_marker(tmp_path: Path) -> None:
    first, second = tmp_path / "a folder", tmp_path / "other"

    lines = _install(first, second)

    assert lines == [
        f"installed: {first}/open-issue",
        f"installed: {second}/open-issue",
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

    assert _install(tmp_path) == [f"updated: {tmp_path}/open-issue"]
    assert (tmp_path / "open-issue" / "SKILL.md").read_text(encoding="utf-8") != "old"


def test_a_folder_wonka_did_not_install_is_left_alone(tmp_path: Path) -> None:
    own = tmp_path / "open-issue"
    own.mkdir()
    (own / "SKILL.md").write_text("mine", encoding="utf-8")

    assert _install(tmp_path) == [f"left alone: {own}, which Wonka did not install"]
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
        f"installed: {home}/.agents/skills/open-issue",
        f"installed: {home}/.claude/skills/open-issue",
    ]

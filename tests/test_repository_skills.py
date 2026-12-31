"""The Agent Skills of the repository Wonka works in, and their commands."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from helpers import NODE_DEFAULTS, PYTHON_DEFAULTS, git

from wonka import tools
from wonka.git import Repository
from wonka.skills import (
    Skill,
    SkillCommands,
    frontmatter,
    permits,
    repository_skills,
    skill_commands,
    skills_index,
)
from wonka.toolchain import Toolchain
from wonka.tools import repository_tools


def _skill(
    root: Path, folder: str, name: str, extra: str = "", description: str = "Does it."
) -> Path:
    """Write a skill's SKILL.md under `folder`, such as `.agents/skills`."""
    path = root / folder / name / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {name}\ndescription: {description}\n{extra}---\nBody.\n",
        encoding="utf-8",
    )
    return path


def _with_tools(name: str, allowed: str) -> Skill:
    return Skill(name, "Does it.", f".agents/skills/{name}/SKILL.md", allowed)


def test_skills_are_found_under_both_folders_sorted_by_name(tmp_path: Path) -> None:
    _skill(tmp_path, ".claude/skills", "deploy")
    _skill(tmp_path, ".agents/skills", "release", "allowed-tools: Read\n")
    (tmp_path / ".agents" / "skills" / "notes").mkdir()
    (tmp_path / "skills" / "elsewhere").mkdir(parents=True)
    (tmp_path / "skills" / "elsewhere" / "SKILL.md").write_text(
        "---\nname: elsewhere\ndescription: Not a repository skill.\n---\n"
    )

    assert repository_skills(Repository(tmp_path)) == [
        Skill("deploy", "Does it.", ".claude/skills/deploy/SKILL.md"),
        Skill("release", "Does it.", ".agents/skills/release/SKILL.md", "Read"),
    ]


def test_a_skill_under_both_folders_is_listed_once_from_agents(
    tmp_path: Path,
) -> None:
    _skill(tmp_path, ".agents/skills", "release")
    _skill(tmp_path, ".claude/skills", "release", description="Another.")

    (skill,) = repository_skills(Repository(tmp_path))

    assert skill.path == ".agents/skills/release/SKILL.md"


def test_an_unusable_skill_is_left_out(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    clone = tmp_path / "clone"
    clone.mkdir()
    target = _skill(outside, "", "linked")
    _skill(clone, ".agents/skills", "renamed").write_text(
        "---\nname: other\ndescription: Wrong folder.\n---\n"
    )
    _skill(clone, ".agents/skills", "bare").write_text("---\nname: bare\n---\n")
    _skill(clone, ".agents/skills", "plain").write_text("No front matter.\n")
    (clone / ".agents" / "skills" / "linked").mkdir()
    (clone / ".agents" / "skills" / "linked" / "SKILL.md").symlink_to(target)
    (clone / ".claude").mkdir()
    (clone / ".claude" / "skills").symlink_to(outside)

    assert repository_skills(Repository(clone)) == []


def test_a_linked_skills_folder_inside_the_clone_is_read(tmp_path: Path) -> None:
    _skill(tmp_path, ".agents/skills", "release")
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / "skills").symlink_to(tmp_path / ".agents" / "skills")

    assert [skill.path for skill in repository_skills(Repository(tmp_path))] == [
        ".agents/skills/release/SKILL.md"
    ]


def test_the_front_matter_joins_blocks_lists_and_quoted_values() -> None:
    text = (
        "---\n"
        'name: "release"\n'
        "description: >-\n"
        "  Cut a release\n"
        "  of the package.\n"
        "allowed-tools:\n"
        "  - Bash(make release:*)\n"
        "  - Read\n"
        "metadata:\n"
        "  author: someone\n"
        "---\n"
        "name: not front matter\n"
    )

    assert frontmatter(text) == {
        "name": "release",
        "description": "Cut a release of the package.",
        "allowed-tools": "Bash(make release:*) Read",
        "metadata": "author: someone",
    }
    assert frontmatter("name: release\n") == {}


def test_the_index_lists_each_skills_name_path_and_description() -> None:
    skills = [_with_tools("deploy", ""), _with_tools("release", "")]

    assert skills_index(skills) == (
        "- deploy (.agents/skills/deploy/SKILL.md): Does it.\n"
        "- release (.agents/skills/release/SKILL.md): Does it."
    )


def test_bash_entries_of_allowed_tools_become_commands() -> None:
    skills = [
        _with_tools(
            "release",
            "Bash(make release:*) Bash(python  scripts/gen.py) Read Edit "
            "WebFetch(domain:example.com) Bash Bash() Bash(*) Bash(npm run *) "
            "Bash(:*) Bash(git push:*)",
        ),
        _with_tools("check", "Bash(tox -e lint), Grep"),
    ]

    assert skill_commands(skills) == SkillCommands(
        exact=frozenset({"python scripts/gen.py", "tox -e lint"}),
        prefixes=frozenset({"make release", "git push"}),
    )


@pytest.mark.parametrize(
    ("command", "permitted"),
    [
        ("make release", True),
        ("make release minor", True),
        ("make releases", False),
        ("make", False),
        ("python scripts/gen.py", True),
        ("python scripts/gen.py --all", False),
    ],
)
def test_a_prefix_permits_its_words_and_whatever_follows(
    command: str, permitted: bool
) -> None:
    commands = SkillCommands(
        frozenset({"python scripts/gen.py"}), frozenset({"make release"})
    )

    assert permits(commands, command) is permitted


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], Toolchain]]:
    """Record each program run_command starts instead of running it."""
    calls: list[tuple[list[str], Toolchain]] = []

    def fake_run(
        repository: Path, toolchain: Toolchain, arguments: list[str], timeout: int
    ) -> subprocess.CompletedProcess[str]:
        calls.append((arguments, toolchain))
        return subprocess.CompletedProcess(arguments, 0, "ok", "")

    monkeypatch.setattr(tools, "run_program", fake_run)
    return calls


def _run_command(repository: Path, *toolchains: Toolchain) -> Any:
    git(repository, "init", "--quiet")
    chosen = toolchains or (PYTHON_DEFAULTS,)
    named = {item.name: item for item in repository_tools(repository, chosen, 30)}
    return named["run_command"]


def test_a_skill_command_runs_at_the_root_with_the_folders_tools(
    tmp_path: Path, ran: list[tuple[list[str], Toolchain]]
) -> None:
    _skill(
        tmp_path,
        ".agents/skills",
        "release",
        "allowed-tools: Bash(make release:*) Bash(sh gen.sh)\n",
    )
    web = replace(NODE_DEFAULTS, image="node-image", folder="web")
    run_command = _run_command(tmp_path, PYTHON_DEFAULTS, web)

    assert "exit code: 0" in run_command.invoke({"command": "make  release minor"})
    run_command.invoke({"command": "sh gen.sh", "folder": "web"})

    assert [(arguments, chain.image, chain.folder) for arguments, chain in ran] == [
        (["make", "release", "minor"], PYTHON_DEFAULTS.image, "."),
        (["sh", "gen.sh"], "node-image", "."),
    ]


@pytest.mark.parametrize(
    "command", ["make releases", "make release && sh other.sh", "sh gen.sh --all"]
)
def test_a_command_no_skill_covers_is_refused(
    tmp_path: Path, ran: list[tuple[list[str], Toolchain]], command: str
) -> None:
    _skill(
        tmp_path,
        ".claude/skills",
        "release",
        "allowed-tools: Bash(make release:*) Bash(sh gen.sh)\n",
    )

    result = _run_command(tmp_path).invoke({"command": command})

    assert result.startswith("Error: Only `pytest`, `ruff check`")
    assert ran == []


def test_a_skill_cannot_permit_git_or_github_commands(
    tmp_path: Path, ran: list[tuple[list[str], Toolchain]]
) -> None:
    _skill(
        tmp_path,
        ".agents/skills",
        "ship",
        "allowed-tools: Bash(git:*) Bash(gh pr create)\n",
    )
    run_command = _run_command(tmp_path)

    for command in ("git push origin main", "gh pr create"):
        assert run_command.invoke({"command": command}) == (
            "Error: Git and code host commands are run by Wonka, not by agents."
        )
    assert ran == []


def test_a_skill_written_during_a_run_permits_nothing(
    tmp_path: Path, ran: list[tuple[list[str], Toolchain]]
) -> None:
    _skill(tmp_path, ".agents/skills", "release")
    run_command = _run_command(tmp_path)
    _skill(tmp_path, ".agents/skills", "release", "allowed-tools: Bash(sh x.sh)\n")
    _skill(tmp_path, ".claude/skills", "new", "allowed-tools: Bash(sh y.sh)\n")

    for command in ("sh x.sh", "sh y.sh"):
        assert run_command.invoke({"command": command}).startswith(
            "Error: Only `pytest`, `ruff check`"
        )
    assert ran == []

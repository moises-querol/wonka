"""The Agent Skills a repository ships, and the commands they permit."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from wonka.git import Repository

# One entry of `allowed-tools`, such as `Read` or `Bash(make release:*)`.
_TOOL_ENTRY = re.compile(r"([^\s(,]+)(?:\(([^)]*)\))?")
# The ending of an entry that permits every command starting with its prefix.
_PREFIX_ENDING = ":*"
_BLOCK_SCALARS = {"|", "|-", "|+", ">", ">-", ">+"}


@dataclass(frozen=True)
class Skill:
    """A skill of the repository, as its SKILL.md's front matter describes it."""

    name: str
    description: str
    path: str
    allowed_tools: str = ""


@dataclass(frozen=True)
class SkillCommands:
    """The commands skills permit: whole commands, and prefixes of commands."""

    exact: frozenset[str] = frozenset()
    prefixes: frozenset[str] = frozenset()


def _unquoted(value: str) -> str:
    if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def frontmatter(text: str) -> dict[str, str]:
    """Read the top-level fields of a SKILL.md's front matter.

    A value continued on indented lines, as a folded or literal block or a
    list, is joined with spaces. Text without front matter has no fields.
    """
    lines = text.replace("\r\n", "\n").split("\n")
    if lines[0].strip() != "---" or "---" not in (line.strip() for line in lines[1:]):
        return {}
    fields: dict[str, list[str]] = {}
    key = ""
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if line[:1] in (" ", "\t") or line.lstrip().startswith("- "):
            if key and (part := line.strip().removeprefix("- ").strip()):
                fields[key].append(_unquoted(part))
        elif ":" in line and not line.startswith("#"):
            key, _, value = line.partition(":")
            key, value = key.strip(), value.strip()
            fields[key] = [] if value in _BLOCK_SCALARS else [_unquoted(value)]
    return {
        key: " ".join(part for part in parts if part) for key, parts in fields.items()
    }


def repository_skills(repository: Repository) -> list[Skill]:
    """Return the repository's skills, sorted by name.

    A SKILL.md without a `name` or `description`, or whose `name` is not its
    folder's, is left out. When two folders hold a skill of the same name, the
    first one, under `.agents/skills`, is kept.
    """
    skills: dict[str, Skill] = {}
    for path, text in repository.skill_files():
        fields = frontmatter(text)
        name, description = fields.get("name", ""), fields.get("description", "")
        if not name or not description or name != PurePosixPath(path).parent.name:
            continue
        skills.setdefault(
            name, Skill(name, description, path, fields.get("allowed-tools", ""))
        )
    return sorted(skills.values(), key=lambda skill: skill.name)


def skills_index(skills: list[Skill]) -> str:
    """List each skill's name, SKILL.md, and description, one per line."""
    return "\n".join(
        f"- {skill.name} ({skill.path}): {skill.description}" for skill in skills
    )


def skill_commands(skills: list[Skill]) -> SkillCommands:
    """Return the commands the skills' `Bash(...)` entries of `allowed-tools` permit.

    `Bash(<command>)` permits that command, and `Bash(<prefix>:*)` every
    command that starts with the prefix's words. Other tools, a bare `Bash`,
    and any other wildcard permit nothing.
    """
    exact: set[str] = set()
    prefixes: set[str] = set()
    for skill in skills:
        for tool, argument in _TOOL_ENTRY.findall(skill.allowed_tools):
            command = " ".join(argument.split())
            if tool != "Bash" or not command:
                continue
            if command.endswith(_PREFIX_ENDING):
                prefix = command.removesuffix(_PREFIX_ENDING).strip()
                if prefix and "*" not in prefix:
                    prefixes.add(prefix)
            elif "*" not in command:
                exact.add(command)
    return SkillCommands(frozenset(exact), frozenset(prefixes))


def permits(commands: SkillCommands, command: str) -> bool:
    """Whether a normalized command is one the skills permit."""
    return command in commands.exact or any(
        command == prefix or command.startswith(f"{prefix} ")
        for prefix in commands.prefixes
    )

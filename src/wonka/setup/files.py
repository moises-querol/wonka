"""The files setup writes: the config file, its profiles folder, and ~/.wonka/.env."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from wonka.config import Config
from wonka.config_file import PROFILES_FOLDER, load_config
from wonka.providers import Provider

CONFIG_EXAMPLE = "config.example.toml"
ENV_EXAMPLE = ".env.example"
PROFILES_EXAMPLE = f"{PROFILES_FOLDER}/example.toml"


class SetupError(ValueError):
    """Setup cannot complete with the values it was given."""


@dataclass(frozen=True)
class Answers:
    """What setup writes: the settings of the config file and one key."""

    provider: Provider
    model: str
    label: str
    draft: str
    key: str = ""
    app_id: str = ""
    app_key_file: str = ""
    repositories: tuple[str, ...] = ()  # to create the label on
    drop_app: bool = False  # sign in with `gh` instead of the configured App
    work_on: tuple[str, ...] = ()  # what `wonka work` takes, when nothing says yet
    services: tuple[str, ...] = ()  # the systemd units to install and start

    def settings(self) -> dict[tuple[str, str], str]:
        """Each `(table, name)` setting of the config file, as TOML values."""
        values = {
            ("roles", "default"): json.dumps(f"{self.provider.name}:{self.model}"),
            ("github", "label"): json.dumps(self.label),
            ("github", "draft"): json.dumps(self.draft),
        }
        if self.app_id:
            values["github", "app_id"] = self.app_id
            values["github", "app_key_file"] = json.dumps(self.app_key_file)
        if self.work_on:
            values["github", "repositories"] = json.dumps(self.work_on)
        return values


def example(name: str) -> str:
    """Read one of the example files or `deploy/` units shipped in the wheel.

    `force-include` puts them in the `wonka` package; a checkout keeps them
    at its root, above `src/wonka`.
    """
    packaged = files("wonka").joinpath(name)
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8")
    for folder in Path(__file__).resolve().parents:
        candidate = folder / name
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    raise SetupError(f"Cannot find the example file {name}.")


def _set(text: str, table: str, name: str, value: str) -> str:
    """Set `name = value` in `[table]`, keeping every other line and comment.

    The value replaces the setting's own line, keeping its trailing comment,
    or else the commented `# name = ` line that documents it. A setting the
    table lacks is added at its end, and a missing table at the end of the
    file.
    """
    lines = text.splitlines(keepends=True)
    header = f"[{table}]"
    start = next((i for i, line in enumerate(lines) if line.strip() == header), None)
    if start is None:
        separator = "\n" if text.strip() else ""
        return f"{text.rstrip()}\n{separator}{header}\n{name} = {value}\n".lstrip()
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].startswith("[")),
        len(lines),
    )
    own = re.compile(rf"{re.escape(name)}\s*=\s*(\"[^\"]*\"|[^\s#]*)(.*)", re.DOTALL)
    commented = re.compile(rf"#\s*{re.escape(name)}\s*=")
    section = range(start + 1, end)
    for index in section:
        if match := own.match(lines[index]):
            lines[index] = f"{name} = {value}{match[2]}"
            return "".join(lines)
    for index in section:
        if commented.match(lines[index]):
            lines[index] = f"{name} = {value}\n"
            return "".join(lines)
    last = max((i for i in section if lines[i].strip()), default=start)
    lines.insert(last + 1, f"{name} = {value}\n")
    return "".join(lines)


def _unset(text: str, table: str, name: str) -> str:
    """Comment out `name` in `[table]`, keeping the line to set it again."""
    lines = text.splitlines(keepends=True)
    inside = False
    own = re.compile(rf"{re.escape(name)}\s*=")
    for index, line in enumerate(lines):
        if line.startswith("["):
            inside = line.strip() == f"[{table}]"
        elif inside and own.match(line):
            lines[index] = f"# {line}"
    return "".join(lines)


def _stage(path: Path, text: str, mode: int | None = None) -> Path:
    """Write `text` to a sibling of `path`, to replace `path` in one step.

    With `mode`, the sibling is created with those permissions, so a key file
    is never readable by others, not even while it is written.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_name(f".{path.name}.new")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    with os.fdopen(
        os.open(staged, flags, mode or 0o666), "w", encoding="utf-8"
    ) as file:
        file.write(text)
    if mode is not None:
        staged.chmod(mode)  # a sibling left by an earlier run keeps its mode
    return staged


def _current(loaded: Config | None) -> dict[tuple[str, str], str]:
    """The settings a config file holds, in the form `Answers.settings` gives."""
    if loaded is None:
        return {}
    current: dict[tuple[str, str], str] = {
        ("github", "label"): json.dumps(loaded.github.label),
        ("github", "draft"): json.dumps(loaded.github.draft),
    }
    default = loaded.roles.get("default")
    if default is not None:
        current["roles", "default"] = json.dumps(
            f"{default.provider.name}:{default.model}"
        )
    if loaded.github.app is not None:
        current["github", "app_id"] = loaded.github.app.app_id
        current["github", "app_key_file"] = json.dumps(str(loaded.github.app.key_file))
    return current


def config_changes(
    answers: Answers, loaded: Config | None
) -> dict[tuple[str, str], str | None]:
    """The settings of `answers` that differ from what the config file holds.

    None removes a setting: the App's, once the answers drop it.
    """
    current = _current(loaded)
    changes: dict[tuple[str, str], str | None] = {
        key: value
        for key, value in answers.settings().items()
        if current.get(key) != value
    }
    if answers.drop_app:
        changes["github", "app_id"] = changes["github", "app_key_file"] = None
    return changes


def write_config(changes: dict[tuple[str, str], str | None], path: Path) -> None:
    """Write `changes` to the config file, keeping all its other lines.

    A new file starts from the example, so it still documents every setting.
    """
    if path.is_file() and not changes:
        print(f"{path} already holds these settings.")
        return
    text = (
        path.read_text(encoding="utf-8") if path.is_file() else example(CONFIG_EXAMPLE)
    )
    for (table, name), value in changes.items():
        text = _set(text, table, name, value) if value else _unset(text, table, name)
    staged = _stage(path, text)
    try:
        load_config(staged, required=True)
    except ValueError:
        staged.unlink()
        raise
    staged.replace(path)
    print(f"Wrote {path}.")


def write_profiles_example(config: Path) -> Path:
    """Create the profiles folder beside `config`, holding the example, if missing.

    Return the folder. One that exists is left as it is, so no file in it is
    ever replaced.
    """
    folder = config.parent / PROFILES_FOLDER
    if not folder.exists():
        target = config.parent / PROFILES_EXAMPLE
        folder.mkdir(parents=True)
        target.write_text(example(PROFILES_EXAMPLE), encoding="utf-8")
        print(f"Wrote {target}.")
    return folder


def env_lines(path: Path, variable: str, key: str) -> list[str] | None:
    """`~/.wonka/.env` with `variable` set to `key`, or None when it already is.

    A new file starts from the example.
    """
    text = path.read_text(encoding="utf-8") if path.is_file() else example(ENV_EXAMPLE)
    lines = text.splitlines()
    entry = f"{variable}={key}"
    if entry in lines:
        return None
    index = next(
        (i for i, line in enumerate(lines) if line.startswith(f"{variable}=")), None
    )
    if index is None:
        lines.append(entry)
    else:
        lines[index] = entry
    return lines


def replaces_a_key(path: Path, variable: str) -> bool:
    """Whether `path` already sets `variable` to a value."""
    if not path.is_file():
        return False
    return any(
        line.startswith(f"{variable}=") and line != f"{variable}="
        for line in path.read_text(encoding="utf-8").splitlines()
    )


def write_env(path: Path, variable: str, lines: list[str]) -> None:
    """Write `~/.wonka/.env`, which only its owner can read; never print the key."""
    _stage(path, "\n".join(lines) + "\n", mode=0o600).replace(path)
    print(f"Wrote {variable} to {path}, readable by you alone.")

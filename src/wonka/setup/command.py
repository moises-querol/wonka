"""The guided setup command: write the config file and ~/.wonka/.env."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import get_args

from wonka import settings
from wonka.config import Config, DraftMode, load_config
from wonka.doctor import command as doctor
from wonka.git import GITHUB_COM, GitHubHost, process
from wonka.git.process import GitError
from wonka.models import Provider, builtin_providers

CONFIG_EXAMPLE = "config.example.toml"
ENV_EXAMPLE = ".env.example"
# One sensible model per built-in provider; a test keeps the two in step.
SUGGESTED_MODELS = {
    "anthropic": "claude-opus-5-5",
    "openai": "gpt-5.6-Terra",
    "mimo": "mimo-v2.6-pro",
    "moonshot": "kimi-k2.6",
    "deepseek": "deepseek-v4-pro",
    "ollama": "qwen3",
}
DRAFT_MODES: tuple[str, ...] = get_args(DraftMode)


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
        return values


def example(name: str) -> str:
    """Read one of the example files shipped in the wheel.

    `force-include` puts both examples in the `wonka` package; a checkout
    keeps them at its root, above `src/wonka`.
    """
    packaged = files("wonka").joinpath(name)
    if packaged.is_file():
        return packaged.read_text(encoding="utf-8")
    for folder in Path(__file__).resolve().parents:
        candidate = folder / name
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    raise SetupError(f"Cannot find the example file {name}.")


def _host(loaded: Config | None) -> GitHubHost:
    return loaded.github.host if loaded is not None else GITHUB_COM


def _hostname(host: GitHubHost) -> list[str]:
    """The `gh auth` arguments that pick an Enterprise host; none for github.com."""
    return ["--hostname", host.hostname] if host.enterprise else []


def github_login(host: GitHubHost = GITHUB_COM) -> bool:
    """Whether `host` needs no login: its token is set or `gh` is signed in."""
    tokens = (
        ("GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
        if host.enterprise
        else ("GH_TOKEN",)
    )
    if any(os.getenv(token) for token in tokens):
        return True
    try:
        process.run(["gh", "auth", "status", *_hostname(host)], timeout=10)
    except GitError:
        return False
    return True


def needs_setup() -> bool:
    """Whether first-run setup is missing: config file, key, or GitHub login."""
    if not settings.config_path().is_file():
        return True
    try:
        loaded = settings.config()
        provider = settings.model_settings(["plan"])["plan"].provider
    except (OSError, ValueError):
        return True
    if provider.api_key_env and not os.getenv(provider.api_key_env):
        return True
    # A GitHub App of its own needs no `gh` login.
    return loaded.github.app is None and not github_login(loaded.github.host)


def create_label(slug: str, label: str, host: GitHubHost = GITHUB_COM) -> str:
    """Create one repository's label and report what happened, never a key."""
    target = f"{host.hostname}/{slug}" if host.enterprise else slug
    try:
        process.run(["gh", "label", "create", label, "--repo", target], timeout=30)
    except GitError as error:
        if "already exists" in str(error):
            return f"Label {label} already exists on {slug}."
        return f"Could not create {label} on {slug}: {error}"
    return f"Created label {label} on {slug}."


def terminal() -> bool:
    """Whether setup may ask questions: its standard input is a terminal."""
    return sys.stdin.isatty()


def _ask(question: str, default: str = "") -> str:
    """Read one answer; an empty answer keeps the value shown as its default."""
    suffix = f" [{default}]" if default else ""
    try:
        return input(f"{question}{suffix}: ").strip() or default
    except EOFError:
        raise SetupError(
            "Standard input ended before setup finished. Run `wonka setup` on a "
            "terminal, or give the answers with --non-interactive."
        ) from None


def confirm(question: str) -> bool:
    return _ask(f"{question} [yes/no]", "no").lower().startswith("y")


def _choose(question: str, options: Sequence[str], default: str) -> str:
    """Ask until the answer is one of `options`, by name or by number."""
    print(", ".join(f"{index} {name}" for index, name in enumerate(options, 1)))
    while True:
        answer = _ask(question, default).lower()
        if answer.isdigit() and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1]
        if answer in options:
            return answer
        print(f"Choose one of: {', '.join(options)}.")


def _ask_until(question: str, default: str, valid: re.Pattern[str]) -> str:
    """Ask until the answer matches `valid`."""
    while not valid.fullmatch(answer := _ask(question, default)):
        print(f"{answer!r} is not valid here.")
    return answer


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


def _write_config(
    answers: Answers, path: Path, loaded: Config | None, interactive: bool
) -> None:
    """Write the config file, changing only the settings that differ.

    A new file starts from the example, so it still documents every setting.
    An existing one keeps all its other lines, and on a terminal it changes
    only once the user confirms.
    """
    existing = path.read_text(encoding="utf-8") if path.is_file() else None
    current = _current(loaded)
    changes = {
        key: value
        for key, value in answers.settings().items()
        if current.get(key) != value
    }
    if existing is not None and not changes:
        print(f"{path} already holds these settings.")
        return
    names = ", ".join(name for _, name in changes)
    if existing is not None and interactive and not confirm(f"Set {names} in {path}?"):
        print(f"Kept {path} unchanged.")
        return
    text = existing if existing is not None else example(CONFIG_EXAMPLE)
    for (table, name), value in changes.items():
        text = _set(text, table, name, value)
    staged = _stage(path, text)
    try:
        load_config(staged, required=True)
    except ValueError:
        staged.unlink()
        raise
    staged.replace(path)
    print(f"Wrote {path}.")


def _write_env(path: Path, variable: str, key: str, interactive: bool) -> None:
    """Set one variable in `~/.wonka/.env`, which only its owner can read.

    A new file starts from the example. The key is never printed, and on a
    terminal an entry that already holds another value changes only once the
    user confirms.
    """
    existing = path.read_text(encoding="utf-8") if path.is_file() else None
    lines = (existing if existing is not None else example(ENV_EXAMPLE)).splitlines()
    entry = f"{variable}={key}"
    index = next(
        (i for i, line in enumerate(lines) if line.startswith(f"{variable}=")), None
    )
    if index is None:
        lines.append(entry)
    elif lines[index] == entry:
        print(f"{path} already sets {variable}.")
        return
    else:
        replacing = existing is not None and lines[index] != f"{variable}="
        if replacing and interactive and not confirm(f"Replace {variable} in {path}?"):
            print(f"Kept {variable} in {path} unchanged.")
            return
        lines[index] = entry
    _stage(path, "\n".join(lines) + "\n", mode=0o600).replace(path)
    print(f"Wrote {variable} to {path}, readable by you alone.")


def _ask_answers(loaded: Config | None) -> Answers:
    """Ask every question, showing what the config file holds as defaults."""
    app_id = app_key_file = ""
    host = _host(loaded)
    if not github_login(host) and (loaded is None or loaded.github.app is None):
        print(f"Wonka acts on {host.hostname} through `gh`, which has no login yet.")
        if confirm("Run `gh auth login` now?"):
            if process.attached(["gh", "auth", "login", *_hostname(host)]):
                print("`gh auth login` did not finish; run it yourself later.")
        elif confirm("Use a GitHub App instead?"):
            app_id = _ask_until("GitHub App ID", "", re.compile(r"[1-9][0-9]*"))
            app_key_file = _ask("App private key file", "~/.wonka/app.pem")

    providers = builtin_providers()
    default = loaded.roles.get("default") if loaded is not None else None
    name = _choose(
        "Provider", list(providers), default.provider.name if default else "anthropic"
    )
    provider = providers[name]
    same = default is not None and default.provider.name == name
    suggested = default.model if default and same else SUGGESTED_MODELS[name]
    model = _ask_until("Model", suggested, re.compile(r"\S+"))

    key = ""
    if provider.api_key_env:
        print(f"{provider.api_key_env} is read without echoing; empty keeps it as is.")
        key = getpass.getpass(f"{provider.api_key_env}: ").strip()

    github = loaded.github if loaded is not None else None
    draft = _choose(
        "When pull requests stay drafts",
        DRAFT_MODES,
        github.draft if github else "until-green",
    )
    label = _ask_until(
        "Label of the issues `wonka work` takes",
        github.label if github else "wonka",
        re.compile(r"\S.*"),
    )
    return Answers(provider, model, label, draft, key, app_id, app_key_file)


def _given_answers(args: argparse.Namespace) -> Answers:
    """Read every answer from the options, naming each one that is missing.

    The provider's key comes from the variable that provider reads.
    """
    provider = builtin_providers().get(args.provider or "")
    given = {
        "--provider": args.provider,
        "--model": args.model,
        "--label": args.label,
        "--draft": args.draft,
    }
    missing = [option for option, value in given.items() if not value]
    variable = provider.api_key_env if provider is not None else None
    key = os.getenv(variable, "") if variable else ""
    if variable and not key:
        missing.append(variable)
    if missing or provider is None:
        raise SetupError(f"Missing values: {', '.join(missing)}.")
    return Answers(provider, args.model, args.label, args.draft, key)


def run(args: argparse.Namespace) -> int:
    """Write the config and key files, then run the doctor's local checks.

    Without `--non-interactive` it asks first. With it, the options are the
    answers and replace what the files hold, so a server can run it again.
    """
    path = settings.config_path()
    loaded = load_config(path, required=True) if path.is_file() else None
    interactive = not args.non_interactive
    try:
        answers = _ask_answers(loaded) if interactive else _given_answers(args)
    except SetupError as error:
        print(f"wonka setup: {error}", file=sys.stderr)
        return 1
    _write_config(answers, path, loaded, interactive)
    if answers.provider.api_key_env and answers.key:
        _write_env(
            settings.home_env_path(),
            answers.provider.api_key_env,
            answers.key,
            interactive,
        )
        # The checks below and a command setup was offered from use the key.
        settings.load_home_env()
    if interactive:
        slug = _ask("Repository to create the label on, empty to stop")
        while slug:
            print(create_label(slug, answers.label, _host(loaded)))
            slug = _ask("Another repository, empty to stop")
    print("Running the doctor's local checks.")
    checklist = doctor.Checklist()
    doctor.local_checks(checklist, args.dotenv)
    print(checklist.summary())
    return int(checklist.failed)

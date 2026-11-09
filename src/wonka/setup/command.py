"""The guided setup command: write the config file and ~/.wonka/.env."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import get_args

from wonka import settings
from wonka.config import AppCredentials, Config, DraftMode, load_config
from wonka.doctor import command as doctor
from wonka.git import GITHUB_COM, GitError, GitHubHost, process
from wonka.models import Provider, builtin_providers
from wonka.setup.prompts import InputEndedError, Lines, Menus, Option, Prompts

CONFIG_EXAMPLE = "config.example.toml"
ENV_EXAMPLE = ".env.example"
# One sensible model per built-in provider; a test keeps the two in step.
SUGGESTED_MODELS = {
    "anthropic": "claude-opus-5-5",
    "openai": "gpt-5.6-Terra",
    "gemini": "gemini-3.6-flash",
    "mimo": "mimo-v2.6-pro",
    "moonshot": "kimi-k2.6",
    "deepseek": "deepseek-v4-pro",
    "qwen": "qwen3.7-plus",
    "zai": "glm-5.3",
    "ollama": "qwen3",
}
DRAFT_MODES: tuple[str, ...] = get_args(DraftMode)
DRAFT_DESCRIPTIONS = {
    "until-green": "a draft until every check passes, then ready for review",
    "always": "every pull request stays a draft",
    "never": "opened ready for review",
}
REPOSITORY = r"[\w.-]+/[\w.-]+"
STEPS = ("GitHub login", "Model", "Pull requests", "Repositories")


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


def github_login(host: GitHubHost) -> bool:
    """Whether `host` needs no login: its token is set or `gh` is signed in."""
    # `gh` also reads this older name of the enterprise variable.
    aliases = ("GITHUB_ENTERPRISE_TOKEN",) if host.enterprise else ()
    if any(os.getenv(token) for token in (host.token_variable, *aliases)):
        return True
    try:
        process.retried(
            lambda: process.run(
                ["gh", "auth", "status", *host.hostname_arguments], timeout=10
            )
        )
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


def create_label(slug: str, label: str, host: GitHubHost) -> str:
    """Create one repository's label and report what happened, never a key."""
    target = f"{host.hostname}/{slug}" if host.enterprise else slug
    try:
        # Repeating is safe: a second attempt finds the label already there.
        process.retried(
            lambda: process.run(
                ["gh", "label", "create", label, "--repo", target], timeout=30
            )
        )
    except GitError as error:
        if "already exists" in str(error):
            return f"Label {label} already exists on {slug}."
        return f"Could not create {label} on {slug}: {error}"
    return f"Created label {label} on {slug}."


def terminal() -> bool:
    """Whether setup may ask questions: its standard input is a terminal."""
    return sys.stdin.isatty()


def prompts() -> Prompts:
    """Arrow-key menus on a terminal, plain lines when either end is piped."""
    return Menus() if terminal() and sys.stdout.isatty() else Lines()


def confirm(question: str, default: bool = False) -> bool:
    return prompts().confirm(question, default)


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


def _config_changes(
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


def _write_config(changes: dict[tuple[str, str], str | None], path: Path) -> None:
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


def _env_lines(path: Path, variable: str, key: str) -> list[str] | None:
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


def _replaces_a_key(path: Path, variable: str) -> bool:
    """Whether `path` already sets `variable` to a value."""
    if not path.is_file():
        return False
    return any(
        line.startswith(f"{variable}=") and line != f"{variable}="
        for line in path.read_text(encoding="utf-8").splitlines()
    )


def _write_env(path: Path, variable: str, lines: list[str]) -> None:
    """Write `~/.wonka/.env`, which only its owner can read; never print the key."""
    _stage(path, "\n".join(lines) + "\n", mode=0o600).replace(path)
    print(f"Wrote {variable} to {path}, readable by you alone.")


def _step(number: int) -> None:
    print(f"\n[{number}/{len(STEPS)}] {STEPS[number - 1]}")


def _listed_repositories(loaded: Config | None) -> list[str]:
    """The repositories to offer for the label: configured ones, then gh's list.

    `gh repo list` names the repositories of `[github]` `org`, or else your
    own; it cannot list an Enterprise host's, and a failure lists none.
    """
    github = loaded.github if loaded is not None else None
    listed = list(github.repositories) if github is not None else []
    if github is None or not github.host.enterprise:
        owner = [github.org] if github is not None and github.org else []
        try:
            output = process.run(
                [
                    "gh",
                    "repo",
                    "list",
                    *owner,
                    "--limit",
                    "100",
                    "--json",
                    "nameWithOwner",
                    "--jq",
                    ".[].nameWithOwner",
                ],
                timeout=30,
            )
        except GitError:
            output = ""
        listed += output.split()
    return list(dict.fromkeys(listed))


def _ask_login(
    ask: Prompts, host: GitHubHost, app: AppCredentials | None
) -> tuple[str, str, bool]:
    """Ask how Wonka signs in; return the App's ID and key file, and if it is dropped.

    Choosing the `gh` login without one runs `gh auth login` on the terminal.
    """
    signed_in = github_login(host)
    options = [
        Option(
            "gh",
            f"your `gh` login on {host.hostname}"
            if signed_in
            else "run `gh auth login` now",
        ),
        Option(
            "app",
            f"GitHub App {app.app_id}, its own bot account"
            if app is not None
            else "a GitHub App, its own bot account",
        ),
    ]
    if not signed_in and app is None:
        options.append(Option("later", "skip; sign in before the first command"))
    login = ask.select("How Wonka signs in", options, "app" if app else "gh")
    app_id = app_key_file = ""
    if login == "app":
        app_id = ask.text(
            "GitHub App ID", app.app_id if app else "", valid=r"[1-9][0-9]*"
        )
        app_key_file = ask.text(
            "App private key file", str(app.key_file) if app else "~/.wonka/app.pem"
        )
        if not Path(app_key_file).expanduser().is_file():
            print(f"{app_key_file} does not exist yet; save the App's key there.")
    elif (
        login == "gh"
        and not signed_in
        and process.attached(["gh", "auth", "login", *host.hostname_arguments])
    ):
        print("`gh auth login` did not finish; run it yourself later.")
    return app_id, app_key_file, app is not None and login != "app"


def _ask_answers(ask: Prompts, loaded: Config | None) -> Answers:
    """Ask every question, showing what the config file holds as defaults."""
    host = _host(loaded)
    github = loaded.github if loaded is not None else None
    _step(1)
    app_id, app_key_file, drop_app = _ask_login(
        ask, host, github.app if github else None
    )

    _step(2)
    providers = builtin_providers()
    default = loaded.roles.get("default") if loaded is not None else None
    name = ask.select(
        "Provider",
        [
            Option(
                name,
                f"{SUGGESTED_MODELS[name]}, "
                + (f"key in {item.api_key_env}" if item.api_key_env else "no key"),
            )
            for name, item in providers.items()
        ],
        default.provider.name if default else "anthropic",
    )
    provider = providers[name]
    same = default is not None and default.provider.name == name
    suggested = default.model if default and same else SUGGESTED_MODELS[name]
    model = ask.text("Model", suggested, valid=r"\S+")

    key = ""
    if variable := provider.api_key_env:
        state = "set; empty keeps it" if os.getenv(variable) else "not set"
        key = ask.secret(f"{variable} ({state}, hidden as you type)")

    _step(3)
    draft = ask.select(
        "When pull requests stay drafts",
        [Option(mode, DRAFT_DESCRIPTIONS[mode]) for mode in DRAFT_MODES],
        github.draft if github else "until-green",
    )
    label = ask.text(
        "Label of the issues `wonka work` takes",
        github.label if github else "wonka",
        valid=r"\S.*",
    )

    _step(4)
    repositories = ask.choose_many(
        f"Repositories to create the label {label} on",
        _listed_repositories(loaded),
        REPOSITORY,
    )
    return Answers(
        provider,
        model,
        label,
        draft,
        key,
        app_id,
        app_key_file,
        tuple(repositories),
        drop_app=drop_app,
    )


def _review(
    path: Path,
    changes: dict[tuple[str, str], str | None],
    env: Path,
    variable: str | None,
    answers: Answers,
) -> list[str]:
    """One line for each file setup writes and each label it creates."""
    review = []
    if changes or not path.is_file():
        assigned = ", ".join(
            f"{name} = {value}" if value else f"{name} removed"
            for (_, name), value in changes.items()
        )
        review.append(f"{path}: {assigned}")
    if variable:
        replacing = (
            " (replaces its current value)" if _replaces_a_key(env, variable) else ""
        )
        review.append(f"{env}: {variable}{replacing}")
    if answers.repositories:
        review.append(f"label {answers.label} on {', '.join(answers.repositories)}")
    return review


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

    Without `--non-interactive` it asks every question, shows what it will
    change, and writes only once you confirm; Ctrl+C before then writes
    nothing. With it, the options are the answers and replace what the files
    hold, so a server can run it again.
    """
    path = settings.config_path()
    env = settings.home_env_path()
    loaded = load_config(path, required=True) if path.is_file() else None
    interactive = not args.non_interactive
    ask = prompts()
    try:
        if interactive:
            print(f"Wonka setup writes settings to {path} and keys to {env}.")
        answers = _ask_answers(ask, loaded) if interactive else _given_answers(args)
        changes = _config_changes(answers, loaded)
        variable = answers.provider.api_key_env if answers.key else None
        env_lines = _env_lines(env, variable, answers.key) if variable else None
        review = _review(path, changes, env, variable if env_lines else None, answers)
        write = not interactive
        if interactive and not review:
            print("\nNothing to change: the files already hold these answers.")
        elif interactive:
            print("\nSetup will write:")
            print("\n".join(f"  {line}" for line in review))
            write = ask.confirm("Write these changes?", default=True)
            if not write:
                print("Wrote nothing.")
    except (SetupError, InputEndedError) as error:
        print(f"wonka setup: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nwonka setup: interrupted; nothing was written.", file=sys.stderr)
        return 130
    if write:
        _write_config(changes, path)
        if variable and env_lines is not None:
            _write_env(env, variable, env_lines)
            # The checks below and a command setup was offered from use the key.
            settings.load_home_env()
        elif variable:
            print(f"{env} already sets {variable}.")
        for slug in answers.repositories:
            print(create_label(slug, answers.label, _host(loaded)))
    print("\nRunning the doctor's local checks.")
    checklist = doctor.Checklist()
    _, models = doctor.local_checks(checklist, args.dotenv)
    if (
        interactive
        and not checklist.failed
        and ask.confirm("Send one small request to check the model and key?", True)
    ):
        doctor.model_probes(checklist, models)
    print(checklist.summary())
    if not checklist.failed and interactive:
        print(
            "\nNext: wonka plan https://github.com/<owner>/<repository>/issues/<number>"
        )
    return int(checklist.failed)

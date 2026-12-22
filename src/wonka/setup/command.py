"""The guided setup command: write the config file and ~/.wonka/.env."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from dotenv import dotenv_values

from wonka import completion, services, settings
from wonka.config import DRAFT_MODES, AppCredentials, Config
from wonka.config_file import PROFILES_FOLDER, load_config
from wonka.doctor import command as doctor
from wonka.doctor.checklist import Checklist
from wonka.git import GITHUB_COM, ISSUE_FORM, GitError, GitHubHost, process
from wonka.providers import builtin_providers
from wonka.setup.files import (
    PROFILES_EXAMPLE,
    Answers,
    SetupError,
    config_changes,
    env_lines,
    replaces_a_key,
    write_config,
    write_env,
    write_profiles_example,
)
from wonka.setup.prompts import InputEndedError, Option, Prompts, prompts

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
    "openrouter": "anthropic/claude-opus-5.5",
    "ollama": "qwen3",
}
DRAFT_DESCRIPTIONS = {
    "until-green": "a draft until every check passes, then ready for review",
    "always": "every pull request stays a draft",
    "never": "opened ready for review",
}
REPOSITORY = r"[\w.-]+/[\w.-]+"
STEPS = ("GitHub login", "Model", "Pull requests", "Repositories", "Background")
WEBHOOK_SECRET = "WONKA_WEBHOOK_SECRET"  # noqa: S105 - a variable's name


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


def _services_unavailable(configured: bool, labelled: list[str]) -> str | None:
    """Say why setup does not offer the systemd units, or None when it does."""
    if services.cron_runs_work():
        return "Your crontab already runs `wonka work`; setup leaves it as it is."
    if problem := services.obstacle():
        return f"Setup cannot install the systemd units: {problem}."
    if not configured and not labelled:
        return (
            "`wonka work` has no repositories to take issues from yet: set "
            "[github] repositories or org, then run setup again."
        )
    return None


def _ask_services(
    ask: Prompts, loaded: Config | None, labelled: list[str]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Ask what systemd keeps running; return its units and what `work` takes.

    `work` needs repositories: with none configured, it takes the `labelled`
    ones, returned for the config file.
    """
    github = loaded.github if loaded is not None else None
    configured = github is not None and bool(github.repositories or github.org)
    if reason := _services_unavailable(configured, labelled):
        print(reason)
        return (), ()
    units = {"skip": (), "work": services.WORK_UNITS}
    options = [
        Option("skip", "change nothing; run Wonka by hand"),
        Option("work", "`wonka work` every 10 minutes"),
    ]
    # The unit reads no other .env, nor this shell's environment.
    if dotenv_values(settings.home_env_path()).get(WEBHOOK_SECRET):
        units["serve"] = services.SERVE_UNITS
        options.append(Option("serve", "that, and `wonka serve` for webhooks"))
    else:
        print(
            f"`wonka serve` can run too once {settings.home_env_path()} sets "
            f"{WEBHOOK_SECRET}."
        )
    present = services.installed()
    current = "work" if services.WORK_TIMER in present else "skip"
    if "serve" in units and services.SERVE in present:
        current = "serve"
    chosen = units[ask.select("What systemd keeps running", options, current)]
    if not chosen:
        return (), ()
    return chosen, () if configured else tuple(labelled)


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

    _step(5)
    units, work_on = _ask_services(ask, loaded, repositories)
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
        work_on=work_on,
        services=units,
    )


def _review(
    path: Path,
    changes: dict[tuple[str, str], str | None],
    env: Path,
    variable: str | None,
    answers: Answers,
) -> list[str]:
    """One line for each file setup writes, label it creates, and unit it starts."""
    review = []
    if changes or not path.is_file():
        assigned = ", ".join(
            f"{name} = {value}" if value else f"{name} removed"
            for (_, name), value in changes.items()
        )
        review.append(f"{path}: {assigned}")
    if not (path.parent / PROFILES_FOLDER).exists():
        review.append(f"{path.parent / PROFILES_EXAMPLE}: the profiles example")
    if variable:
        replacing = (
            " (replaces its current value)" if replaces_a_key(env, variable) else ""
        )
        review.append(f"{env}: {variable}{replacing}")
    if answers.repositories:
        review.append(f"label {answers.label} on {', '.join(answers.repositories)}")
    if units := services.pending(answers.services):
        review.append(f"{services.unit_folder()}, then started: {', '.join(units)}")
    return review


def _install_completion(parser: argparse.ArgumentParser) -> None:
    """Install Tab completion for the login shell, if Wonka has a script for it."""
    shell = completion.login_shell()
    if shell is not None:
        print(completion.install(parser, shell))


def _install_services(units: tuple[str, ...]) -> None:
    """Install and start `units`; the doctor's checks that follow say how they are."""
    try:
        services.install(units)
    except (GitError, OSError) as error:
        print(f"Could not start the systemd units: {error}")
    else:
        print(f"systemd runs {', '.join(units)}.")


def _point_to_profiles(answers: Answers, config: Path) -> None:
    """Say that one model runs every role, and where profiles change that."""
    folder = config.parent / PROFILES_FOLDER
    example = config.parent / PROFILES_EXAMPLE
    shows = f"; {example} shows how." if example.is_file() else "."
    print(
        f"\nEvery role runs {answers.provider.name}:{answers.model} unless"
        " [roles] names another."
    )
    print(f"Profiles in {folder}, named in [roles], give a role its own model")
    print(f"and tuning{shows}")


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
        changes = config_changes(answers, loaded)
        variable = answers.provider.api_key_env if answers.key else None
        new_env = env_lines(env, variable, answers.key) if variable else None
        review = _review(path, changes, env, variable if new_env else None, answers)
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
        write_config(changes, path)
        write_profiles_example(path)
        _point_to_profiles(answers, path)
        if variable and new_env is not None:
            write_env(env, variable, new_env)
            # The checks below and a command setup was offered from use the key.
            settings.load_home_env()
        elif variable:
            print(f"{env} already sets {variable}.")
        for slug in answers.repositories:
            print(create_label(slug, answers.label, _host(loaded)))
        if answers.services:
            _install_services(answers.services)
    elif not review:
        _point_to_profiles(answers, path)
    _install_completion(args.parser)
    print("\nRunning the doctor's local checks.")
    checklist = Checklist()
    _, models = doctor.local_checks(checklist, args.dotenv)
    if (
        interactive
        and not checklist.failed
        and ask.confirm("Send one small request to check the model and key?", True)
    ):
        doctor.model_probes(checklist, models)
    print(checklist.summary())
    if not checklist.failed and interactive:
        print(f"\nNext: wonka plan {ISSUE_FORM}")
    return int(checklist.failed)

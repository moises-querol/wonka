"""Command-line interface for Wonka."""

from __future__ import annotations

import argparse
import importlib
import logging
import os
import sys
from contextlib import nullcontext
from importlib.metadata import version
from types import ModuleType
from typing import NoReturn, get_args

from dotenv import find_dotenv, load_dotenv

from wonka import completion
from wonka.config import DRAFT_MODES, ROLES
from wonka.db import command as db_command
from wonka.git import AppError, GitError
from wonka.output import is_stamped, print_warning, stamped_output
from wonka.providers import ModelCallError, builtin_providers
from wonka.settings import (
    config,
    load_home_env,
    model_settings,
    reset_profile,
    set_profile,
)
from wonka.setup import prompts
from wonka.spinner import CLEAR_LINE
from wonka.store import SchemaChangedError, UsageGroup, branch

# The commands a timer, cron, or a service manager runs, so their output is a log.
_LOGGED = ("work", "serve", "clean")
# The commands that need no model: they inspect, clean, set up, or edit.
_LOCAL = (
    "status",
    "usage",
    "clean",
    "doctor",
    "setup",
    "sandbox",
    "db",
)
# The module whose `run` carries out each command. A command's module is
# imported only when the command runs, so commands that call no model never
# import a model SDK; see AGENTS.md.
_MODULES = {
    "setup": "wonka.setup.command",
    "doctor": "wonka.doctor.command",
    "plan": "wonka.plan.command",
    "apply": "wonka.apply.command",
    "work": "wonka.work.command",
    "serve": "wonka.serve.command",
    "status": "wonka.status.command",
    "usage": "wonka.usage.command",
    "clean": "wonka.clean.command",
    "sandbox": "wonka.sandbox.command",
}
COMMANDS = {
    "setup": "Guide the first run: write the config file and keys",
    "doctor": "Check the setup and repository access",
    "plan": "Write the plan for an issue, or edit it with --edit",
    "apply": "Carry out an issue's plan, or follow up on its pull request",
    "work": "Take the next action on every open issue labelled for Wonka",
    "serve": "Act on GitHub webhook deliveries as they arrive",
    "status": "List the issues Wonka is working on",
    "usage": "Show the tokens used per day, hour, model, role, or issue",
    "clean": "Delete the clones of issues whose pull request is merged or closed",
    "sandbox": "Open an issue's clone in its sandbox, or run a command there",
    "db": "Show, upgrade, or downgrade the schema of Wonka's database",
}
# Commands `wonka --help` leaves out: they still run, show their own help,
# and complete. The schema upgrades itself, so `db` only downgrades and
# repairs; `clean` is for a clean-up by hand and for `--purge`.
HIDDEN = ("db", "clean")
# The flags that each run a command with the arguments after them, so
# `wonka -p <url>` is `wonka plan <url>`.
SHORT_FLAGS = {
    "-p": "plan",
    "-a": "apply",
    "-w": "work",
    "-s": "status",
    "-d": "doctor",
    "-u": "usage",
}
_SHORT_NAMES = {command: flag for flag, command in SHORT_FLAGS.items()}
# How a command that takes an issue names it; the URL is on [github] url.
_ISSUE = "<owner>/<repository>#<number>, or the issue's URL"


class _HelpParser(argparse.ArgumentParser):
    """The top-level parser, whose help lists the commands and flags."""

    def format_help(self) -> str:
        names = {
            name: f"{name}, {_SHORT_NAMES[name]}" if name in _SHORT_NAMES else name
            for name in COMMANDS
            if name not in HIDDEN
        }
        width = max(len(shown) for shown in names.values()) + 4
        commands = "".join(
            f"  {shown:<{width}}{COMMANDS[name]}\n" for name, shown in names.items()
        )
        return (
            "Turn GitHub issues into reviewed pull requests\n\n"
            "Usage:\n"
            "  wonka [flags]\n"
            "  wonka [command]\n\n"
            "Available Commands:\n"
            f"{commands}\n"
            "Flags:\n"
            "  -h, --help      help for wonka\n"
            "  -v, --version   version for wonka\n\n"
            'Use "wonka [command] --help" for more information about a command.\n'
        )


def _configure_logging(debug: bool) -> None:
    """Send Wonka's own log to stdout: its steps, and every detail when debugging.

    Only the `wonka` logger is touched, so libraries stay quiet.
    """
    logger = logging.getLogger("wonka")
    logger.handlers.clear()
    logger.propagate = False
    logger.setLevel(logging.DEBUG if debug else logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    # On a terminal, a step first clears the spinner's line.
    clear = CLEAR_LINE if sys.stdout.isatty() else ""
    handler.setFormatter(
        logging.Formatter(f"{clear}%(asctime)s %(message)s", "%H:%M:%S")
    )
    logger.addHandler(handler)


def _fail(parser: argparse.ArgumentParser, message: str) -> NoReturn:
    """Stop with an error that is not about the arguments, so without usage."""
    parser.exit(2, _error_line(parser, message))


def _error_line(parser: argparse.ArgumentParser, message: str) -> str:
    """The error as a line of its own; a log's header already says it is one."""
    return f"{message}\n" if is_stamped() else f"{parser.prog}: error: {message}\n"


def _positive_integer(value: str) -> int:
    """Parse a whole number of at least 1, such as a count of workers."""
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _module(command: str) -> ModuleType:
    """Import the module of `command`, which runs it with its `run`."""
    return importlib.import_module(_MODULES[command])


def _offer_setup(parser: argparse.ArgumentParser, dotenv: str) -> None:
    """Offer `wonka setup` on a terminal when first-run setup is missing.

    The command goes on afterwards with the keys setup wrote. Without a
    terminal it goes on at once and fails with its usual error.
    """
    if not prompts.terminal():
        return
    setup = _module("setup")
    if not setup.needs_setup():
        return
    print("Wonka is not set up: a config file, model key, or GitHub login is missing.")
    if not prompts.confirm("Run `wonka setup` now?"):
        return
    setup.run(argparse.Namespace(non_interactive=False, dotenv=dotenv, parser=parser))


def _parser(dotenv: str) -> argparse.ArgumentParser:
    """Build the parser of every command; `dotenv` reaches those that report it."""
    parser = _HelpParser(prog="wonka")
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {version('wonka-factory')}",
    )
    for flag, command in SHORT_FLAGS.items():
        parser.add_argument(
            flag, action=completion.CommandFlag, command=command, help=COMMANDS[command]
        )
    debug = argparse.ArgumentParser(add_help=False)
    debug.add_argument(
        "--debug",
        action="store_true",
        help="also show every detail: git and gh commands, tool calls",
    )
    profile = argparse.ArgumentParser(add_help=False)
    profile.add_argument(
        "--profile",
        metavar="NAME",
        help=(
            "run every role of this call with this profile of profiles/*.toml, "
            "whatever [roles] and WONKA_MODEL say"
        ),
    )
    # Each command keeps argparse's own help; only `wonka --help` is custom.
    commands = parser.add_subparsers(
        dest="command",
        metavar="<command>",
        required=True,
        parser_class=argparse.ArgumentParser,
    )
    plan = commands.add_parser("plan", parents=[debug, profile], help=COMMANDS["plan"])
    plan.add_argument("issue", help=f"issue to plan: {_ISSUE}")
    plan.add_argument(
        "--edit",
        action="store_true",
        help="open the stored plan in $EDITOR instead, and save it on exit",
    )
    apply = commands.add_parser(
        "apply", parents=[debug, profile], help=COMMANDS["apply"]
    )
    apply.add_argument("issue", help=f"issue whose plan to apply: {_ISSUE}")
    work = commands.add_parser("work", parents=[debug, profile], help=COMMANDS["work"])
    work.add_argument(
        "--workers",
        type=_positive_integer,
        default=None,
        metavar="N",
        help="issues `work` takes the next action on at once",
    )
    work.add_argument(
        "--yolo",
        action="store_true",
        help=(
            "merge green pull requests of any size, ignore "
            "max_open_pull_requests, and run one issue per CPU, at most 4, "
            "unless --workers"
        ),
    )
    work.add_argument(
        "repository",
        nargs="?",
        help=(
            "<owner>/<repository>, or its URL, to work on; without it, [github] "
            "repositories or org of the config file"
        ),
    )
    commands.add_parser("serve", parents=[debug], help=COMMANDS["serve"])
    doctor = commands.add_parser("doctor", parents=[debug], help=COMMANDS["doctor"])
    doctor.add_argument(
        "url",
        nargs="?",
        help="issue or repository to diagnose: <owner>/<repository>[#<number>], "
        "or its URL",
    )
    doctor.add_argument(
        "--models",
        action="store_true",
        help="make one live tool-call request per model",
    )
    doctor.set_defaults(dotenv=dotenv)
    status = commands.add_parser("status", parents=[debug], help=COMMANDS["status"])
    shown = status.add_mutually_exclusive_group()
    shown.add_argument(
        "issue", nargs="?", help=f"print the log of the issue as JSON: {_ISSUE}"
    )
    shown.add_argument(
        "--lessons",
        metavar="OWNER/REPOSITORY",
        help="print the lessons Wonka learned on a repository, given as "
        "<owner>/<repository> or its URL",
    )
    shown.add_argument(
        "--all",
        action="store_true",
        help="also list issues whose pull request is merged or closed",
    )
    shown.add_argument(
        "--history",
        metavar="REPOSITORY",
        help=(
            "print the history of <owner>/<repository>'s finished issues as "
            "JSON instead, with [serve] workers"
        ),
    )
    status.add_argument(
        "--json",
        action="store_true",
        help="print a JSON list with exact totals per issue, for scripts",
    )
    usage = commands.add_parser("usage", parents=[debug], help=COMMANDS["usage"])
    usage.add_argument(
        "--by",
        choices=get_args(UsageGroup),
        default="day",
        help="what to add the usage up by, besides its repository; day by default",
    )
    usage.add_argument(
        "--days",
        type=_positive_integer,
        default=1,
        metavar="N",
        help="show the last N UTC days, today included; only today by default",
    )
    usage.add_argument(
        "--json",
        action="store_true",
        help="print a JSON list with exact token counts, for scripts",
    )
    clean = commands.add_parser("clean", parents=[debug], help=COMMANDS["clean"])
    clean.add_argument(
        "--purge",
        action="store_true",
        help="delete the whole folder of a finished issue, its log included",
    )
    sandbox = commands.add_parser(
        "sandbox",
        parents=[debug],
        help=COMMANDS["sandbox"],
        usage=(
            "wonka sandbox [-h] [--debug] [--install] [--write] [--folder FOLDER] "
            "issue [-- command ...]"
        ),
        epilog="The command after -- runs in the container; a shell by default.",
    )
    sandbox.add_argument("issue", help=_ISSUE)
    sandbox.add_argument(
        "--install",
        action="store_true",
        help="use an install's network and uv cache instead of no network; "
        "keeps changes to the clone",
    )
    sandbox.add_argument(
        "--write",
        action="store_true",
        help="keep changes to the clone instead of losing them on exit",
    )
    sandbox.add_argument(
        "--folder",
        default=".",
        help="the folder whose toolchain's container to open, such as web; "
        "the root by default",
    )
    sandbox.set_defaults(arguments=[])
    db_command.add_parser(commands, [debug], COMMANDS["db"])
    setup = commands.add_parser("setup", parents=[debug], help=COMMANDS["setup"])
    setup.add_argument(
        "--non-interactive",
        action="store_true",
        help="write the files from the options below without prompting",
    )
    setup.add_argument("--provider", choices=list(builtin_providers()))
    setup.add_argument("--model", help="model name, such as claude-opus-5-5")
    setup.add_argument("--label", help="label of the issues `wonka work` takes")
    setup.add_argument(
        "--draft",
        choices=DRAFT_MODES,
        help="when pull requests stay drafts",
    )
    setup.set_defaults(dotenv=dotenv, parser=parser)
    return parser


def _expand_short_flag(parser: argparse.ArgumentParser, argv: list[str]) -> list[str]:
    """The arguments with a leading short flag turned into its command's name.

    A command or another short flag right after it is refused, naming both.
    """
    if not argv or argv[0] not in SHORT_FLAGS:
        return argv
    flag, command = argv[0], SHORT_FLAGS[argv[0]]
    following = argv[1] if len(argv) > 1 else None
    if following in SHORT_FLAGS or following in COMMANDS:
        parser.error(
            f"{flag} already runs `{command}`: give {flag} or {following}, not both"
        )
    return [command, *argv[1:]]


def _parse(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    """Parse the arguments; what follows `wonka sandbox`'s first `--` is its command.

    It is split off here because argparse before Python 3.12 cannot take a list
    of positionals after an option, and later `--` belong to the command.
    """
    argv = _expand_short_flag(parser, argv)
    if argv[:1] != ["sandbox"] or "--" not in argv:
        return parser.parse_args(argv)
    separator = argv.index("--")
    args = parser.parse_args(argv[:separator])
    args.arguments = argv[separator + 1 :]
    return args


def _require_keys(parser: argparse.ArgumentParser, command: str) -> None:
    """Stop unless the keys of the models the command will use are set.

    Local inspection needs no model, and `clean` only the lessons role when it
    learns, which reports its own failure. `plan` uses the plan role only;
    `apply`, `work`, and `serve` use them all. Doctor reports configuration
    failures as checklist lines instead of stopping here.
    """
    roles = ["plan"] if command == "plan" else list(ROLES)
    for settings in model_settings(roles).values():
        api_key = settings.provider.api_key_env
        if api_key and not os.getenv(api_key):
            _fail(parser, f"{api_key} is required. Add it to .env or export it.")


def _refresh_completion(parser: argparse.ArgumentParser) -> None:
    """Rewrite an installed Tab completion that an upgrade made stale.

    A failed write only warns: completion must never stop a command.
    """
    try:
        completion.refresh(parser)
    except OSError as error:
        print_warning(
            f"Tab completion not refreshed: {error}", f"{parser.prog}: warning"
        )


def _run(parser: argparse.ArgumentParser, args: argparse.Namespace, dotenv: str) -> int:
    """Run the command with the roles' profile of `--profile`, if given.

    The key check resolves every role it needs, so an unknown profile stops
    the command there, before anything is cloned.
    """
    token = set_profile(getattr(args, "profile", None))
    try:
        if args.command not in _LOCAL and not getattr(args, "edit", False):
            _offer_setup(parser, dotenv)
            config()
            _require_keys(parser, args.command)
        handler = getattr(args, "handler", None) or _module(args.command).run
        return handler(args)
    finally:
        reset_profile(token)


def main(argv: list[str] | None = None) -> int:
    """Run the Wonka CLI."""
    dotenv = find_dotenv(usecwd=True)
    load_dotenv(dotenv)
    load_home_env()
    parser = _parser(dotenv)
    args = _parse(parser, sys.argv[1:] if argv is None else argv)
    _configure_logging(args.debug)
    with stamped_output() if args.command in _LOGGED else nullcontext():
        return _run_reporting(parser, args, dotenv)


def _run_reporting(
    parser: argparse.ArgumentParser, args: argparse.Namespace, dotenv: str
) -> int:
    """Run the command, ending in one line when it fails in a known way."""
    try:
        _refresh_completion(parser)
        branch.use_branch_copies(branch.dev_mode(os.environ.get(branch.DEV)))
        return _run(parser, args, dotenv)
    except ModelCallError as error:
        _fail(parser, str(error))
    except SchemaChangedError as error:
        # A newer Wonka upgraded the database: this process stops, and a
        # service manager starts it again on the new version.
        print(_error_line(parser, str(error)), end="", file=sys.stderr)
        return 1
    except (AppError, GitError, OSError, ValueError) as error:
        _fail(parser, str(error))
    except KeyboardInterrupt:
        parser.exit(
            130,
            f"{parser.prog}: interrupted. Run the same command again to continue.\n",
        )


if __name__ == "__main__":
    raise SystemExit(main())

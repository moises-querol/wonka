"""Command-line interface for Wonka."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from importlib.metadata import version
from typing import NoReturn

import anthropic
import openai
from dotenv import find_dotenv, load_dotenv
from langchain_anthropic.chat_models import AnthropicInvalidRequestError
from langchain_core.exceptions import (
    ModelAPIError,
    ModelAuthenticationError,
    ModelConnectionError,
    ModelError,
    ModelNotFoundError,
    ModelPermissionDeniedError,
    ModelRateLimitError,
    ModelTimeoutError,
)

from wonka import completion
from wonka.agent import StepLimitError, TimeLimitError
from wonka.apply import command as apply_command
from wonka.clean import command as clean_command
from wonka.config import ROLES
from wonka.dashboard import command as dashboard_command
from wonka.db import command as db_command
from wonka.doctor import command as doctor_command
from wonka.estimate import command as estimate_command
from wonka.git import AppError, GitError
from wonka.models import builtin_providers, is_out_of_credit
from wonka.plan import command as plan_command
from wonka.sandbox import command as sandbox_command
from wonka.serve import command as serve_command
from wonka.settings import (
    config,
    load_home_env,
    model_settings,
    reset_profile,
    set_profile,
)
from wonka.setup import command as setup_command
from wonka.spinner import CLEAR_LINE
from wonka.status import command as status_command
from wonka.status import stored
from wonka.store import SchemaChangedError, branch
from wonka.work import command as work_command

_OUT_OF_CREDIT = (
    "The model provider account is out of credit. Top up its balance or switch "
    "to another model in the config file."
)
# The commands that need no model: they inspect, clean, set up, or edit.
_LOCAL = (
    "status",
    "dashboard",
    "log",
    "lessons",
    "clean",
    "doctor",
    "setup",
    "sandbox",
    "db",
    "completion",
)
COMMANDS = {
    "setup": "Guide the first run: write the config file and keys",
    "doctor": "Check the setup and repository access",
    "plan": "Write the plan for an issue, or edit it with --edit",
    "apply": "Carry out an issue's plan, or follow up on its pull request",
    "work": "Take the next action on every open issue labelled for Wonka",
    "serve": "Act on GitHub webhook deliveries as they arrive",
    "estimate": "Estimate the tokens and timeline of a repository's open issues",
    "status": "List the issues Wonka is working on",
    "dashboard": "Serve a read-only web page of the issues on this machine",
    "log": "Print an issue's log as JSON",
    "lessons": "Print the lessons Wonka learned on a repository",
    "clean": "Delete the clones of issues whose pull request is merged or closed",
    "sandbox": "Open an issue's clone in its sandbox, or run a command there",
    "db": "Show, upgrade, or downgrade the schema of Wonka's database",
    "completion": "Print the shell completion script for bash, zsh, or fish",
}


class _HelpParser(argparse.ArgumentParser):
    """The top-level parser, whose help lists the commands and flags."""

    def format_help(self) -> str:
        width = max(len(name) for name in COMMANDS) + 4
        commands = "".join(
            f"  {name:<{width}}{summary}\n" for name, summary in COMMANDS.items()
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
    parser.exit(2, f"{parser.prog}: error: {message}\n")


def _positive_integer(value: str) -> int:
    """Parse a whole number of at least 1, such as a count of workers."""
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def _offer_setup(parser: argparse.ArgumentParser, dotenv: str) -> None:
    """Offer `wonka setup` on a terminal when first-run setup is missing.

    The command goes on afterwards with the keys setup wrote. Without a
    terminal it goes on at once and fails with its usual error.
    """
    if not setup_command.terminal() or not setup_command.needs_setup():
        return
    print("Wonka is not set up: a config file, model key, or GitHub login is missing.")
    if not setup_command.confirm("Run `wonka setup` now?"):
        return
    setup_command.run(
        argparse.Namespace(non_interactive=False, dotenv=dotenv, parser=parser)
    )


def _parser(dotenv: str) -> argparse.ArgumentParser:
    """Build the parser of every command; `dotenv` reaches those that report it."""
    parser = _HelpParser(prog="wonka")
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"%(prog)s {version('wonka-factory')}",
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
    plan.add_argument("issue", help="URL of the GitHub issue to plan")
    plan.add_argument(
        "--edit",
        action="store_true",
        help="open the stored plan in $EDITOR instead, and save it on exit",
    )
    plan.set_defaults(handler=plan_command.run)
    apply = commands.add_parser(
        "apply", parents=[debug, profile], help=COMMANDS["apply"]
    )
    apply.add_argument("issue", help="URL of the GitHub issue whose plan to apply")
    apply.set_defaults(handler=apply_command.run)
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
            "<owner>/<repository> to work on; without it, [github] "
            "repositories or org of the config file"
        ),
    )
    work.set_defaults(handler=work_command.run)
    serve = commands.add_parser("serve", parents=[debug], help=COMMANDS["serve"])
    serve.set_defaults(handler=serve_command.run)
    estimate = commands.add_parser(
        "estimate", parents=[debug], help=COMMANDS["estimate"]
    )
    estimate.add_argument("repository", help="<owner>/<repository> to estimate")
    estimate.add_argument(
        "--milestone", metavar="NAME", help="estimate only this milestone's issues"
    )
    estimate.add_argument(
        "--workers",
        type=_positive_integer,
        default=None,
        metavar="N",
        help="issues Wonka works on at once; [serve] workers by default",
    )
    estimate.set_defaults(handler=estimate_command.run)
    doctor = commands.add_parser("doctor", parents=[debug], help=COMMANDS["doctor"])
    doctor.add_argument(
        "url", nargs="?", help="GitHub issue or repository URL to diagnose"
    )
    doctor.add_argument(
        "--models",
        action="store_true",
        help="make one live tool-call request per model",
    )
    doctor.set_defaults(handler=doctor_command.run, dotenv=dotenv, parser=parser)
    status = commands.add_parser("status", parents=[debug], help=COMMANDS["status"])
    status.add_argument(
        "--all",
        action="store_true",
        help="also list issues whose pull request is merged or closed",
    )
    status.add_argument(
        "--json",
        action="store_true",
        help="print a JSON list with exact totals per issue, for scripts",
    )
    status.set_defaults(handler=status_command.run)
    dashboard = commands.add_parser(
        "dashboard", parents=[debug], help=COMMANDS["dashboard"]
    )
    dashboard.add_argument(
        "--port",
        type=int,
        default=dashboard_command.DEFAULT_PORT,
        metavar="N",
        help=f"port to serve on at {dashboard_command.HOST} "
        f"(default: {dashboard_command.DEFAULT_PORT})",
    )
    dashboard.set_defaults(handler=dashboard_command.run)
    log = commands.add_parser("log", parents=[debug], help=COMMANDS["log"])
    log.add_argument("issue", help="URL of the GitHub issue")
    log.set_defaults(handler=stored.print_log)
    lessons = commands.add_parser("lessons", parents=[debug], help=COMMANDS["lessons"])
    lessons.add_argument("repository", help="<owner>/<repository>")
    lessons.set_defaults(handler=stored.print_lessons)
    clean = commands.add_parser("clean", parents=[debug], help=COMMANDS["clean"])
    clean.add_argument(
        "--purge",
        action="store_true",
        help="delete the whole folder of a finished issue, its log included",
    )
    clean.set_defaults(handler=clean_command.run)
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
    sandbox.add_argument("issue", help="issue URL, or <owner>/<repository>/<number>")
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
    sandbox.set_defaults(handler=sandbox_command.run, arguments=[])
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
        choices=setup_command.DRAFT_MODES,
        help="when pull requests stay drafts",
    )
    setup.set_defaults(handler=setup_command.run, dotenv=dotenv, parser=parser)
    scripted = commands.add_parser("completion", help=COMMANDS["completion"])
    scripted.add_argument("shell", choices=completion.SHELLS)
    scripted.add_argument(
        "--install",
        action="store_true",
        help="write the script where the shell loads it from, instead of "
        "printing it: bash-completion's or fish's folder, or ~/.zfunc for zsh",
    )
    scripted.set_defaults(
        handler=lambda args: completion.run(parser, args), debug=False
    )
    return parser


def _parse(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    """Parse the arguments; what follows `wonka sandbox`'s first `--` is its command.

    It is split off here because argparse before Python 3.12 cannot take a list
    of positionals after an option, and later `--` belong to the command.
    """
    if argv[:1] != ["sandbox"] or "--" not in argv:
        return parser.parse_args(argv)
    separator = argv.index("--")
    args = parser.parse_args(argv[:separator])
    args.arguments = argv[separator + 1 :]
    return args


def _require_keys(parser: argparse.ArgumentParser, command: str) -> None:
    """Stop unless the keys of the models the command will use are set.

    Local inspection needs no model, and `clean` only the lessons role when it
    learns, which reports its own failure. `plan` uses the plan role only, and
    so does `estimate`, to size an issue without a plan;
    `apply`, `work`, and `serve` use them all. Doctor reports configuration
    failures as checklist lines instead of stopping here.
    """
    roles = ["plan"] if command in ("plan", "estimate") else list(ROLES)
    for settings in model_settings(roles).values():
        api_key = settings.provider.api_key_env
        if api_key and not os.getenv(api_key):
            _fail(parser, f"{api_key} is required. Add it to .env or export it.")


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
        return args.handler(args)
    finally:
        reset_profile(token)


def main(argv: list[str] | None = None) -> int:
    """Run the Wonka CLI."""
    dotenv = find_dotenv(usecwd=True)
    load_dotenv(dotenv)
    load_home_env()
    parser = _parser(dotenv)
    try:
        args = _parse(parser, sys.argv[1:] if argv is None else argv)
        _configure_logging(args.debug)
        branch.use_branch_copies(branch.dev_mode(os.environ.get(branch.DEV)))
        return _run(parser, args, dotenv)
    except ModelNotFoundError as error:
        _fail(
            parser,
            f"A model is unavailable: {error}. Set WONKA_MODEL or the models "
            "of the config file to models available to the provider accounts.",
        )
    except ModelRateLimitError as error:
        if is_out_of_credit(error):
            _fail(parser, _OUT_OF_CREDIT)
        _fail(
            parser,
            "Model provider rejected the request. Check rate limits, available "
            "credits, billing settings, and model configuration. Purchase credits "
            "if needed.",
        )
    except AnthropicInvalidRequestError as error:
        if "credit balance" in str(error):
            _fail(
                parser,
                "Anthropic credit balance is too low. Purchase credits or "
                "upgrade your Anthropic plan.",
            )
        _fail(parser, f"Anthropic rejected the request: {error}")
    except (ModelAuthenticationError, ModelPermissionDeniedError):
        _fail(
            parser,
            "The model provider rejected the API key. Check the key of the "
            "configured model in .env.",
        )
    except ModelTimeoutError:
        _fail(
            parser,
            "The model did not answer within its time limit. Run the command "
            "again, or raise timeout_seconds in the config file if it keeps "
            "happening.",
        )
    except (ModelConnectionError, ModelAPIError) as error:
        _fail(
            parser,
            f"The model provider is unavailable: {error}. Run the command "
            "again; `apply` continues from where it stopped.",
        )
    except ModelError as error:
        _fail(parser, f"The model request failed: {error}")
    # LangChain leaves a status it does not classify, such as DeepSeek's 402
    # for a spent balance, as the provider SDK raised it.
    except (anthropic.APIStatusError, openai.APIStatusError) as error:
        if is_out_of_credit(error):
            _fail(parser, _OUT_OF_CREDIT)
        _fail(parser, f"The model provider rejected the request: {error}")
    except TimeLimitError:
        _fail(
            parser,
            "The agent ran out of time before finishing. Run the command "
            "again, or raise agent_timeout_seconds in [apply] of the config "
            "file to allow more.",
        )
    except StepLimitError:
        _fail(
            parser,
            "The agent used all of its steps before finishing. Raise "
            "its role's limit in [max_agent_steps] in the config file to allow "
            "more.",
        )
    except SchemaChangedError as error:
        # A newer Wonka upgraded the database: this process stops, and a
        # service manager starts it again on the new version.
        print(f"{parser.prog}: error: {error}", file=sys.stderr)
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

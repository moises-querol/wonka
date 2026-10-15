"""Command-line interface for Wonka."""

from __future__ import annotations

import argparse
import logging
import os
import sys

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

from wonka.agent import StepLimitError
from wonka.git import GitError
from wonka.implement import command as implement_command
from wonka.models import ModelFactory
from wonka.plan import command as plan_command
from wonka.settings import model_name, review_model_name
from wonka.work import command as work_command


def _configure_logging(debug: bool) -> None:
    """Send Wonka's own step-by-step log to stderr when debugging is on.

    Only the `wonka` logger is touched, so libraries stay quiet.
    """
    logger = logging.getLogger("wonka")
    logger.handlers.clear()
    logger.propagate = not debug
    logger.setLevel(logging.DEBUG if debug else logging.NOTSET)
    if debug:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
        logger.addHandler(handler)


def main(argv: list[str] | None = None) -> int:
    """Run the Wonka CLI."""
    load_dotenv(find_dotenv(usecwd=True))
    parser = argparse.ArgumentParser(prog="wonka")
    debug = argparse.ArgumentParser(add_help=False)
    debug.add_argument(
        "--debug",
        action="store_true",
        help="show every step on stderr: git and gh commands, tool calls, results",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan", parents=[debug])
    plan.add_argument("issue", help="URL of the GitHub issue to plan")
    plan.set_defaults(handler=plan_command.run)
    implement = commands.add_parser("implement", parents=[debug])
    implement.add_argument("plan", help="plan.md written by `wonka plan`")
    implement.set_defaults(handler=implement_command.run)
    work = commands.add_parser("work", parents=[debug])
    work.add_argument(
        "repository", help="<owner>/<repository> whose labelled issues to work on"
    )
    work.set_defaults(handler=work_command.run)
    try:
        args = parser.parse_args(argv)
        _configure_logging(args.debug)
        models = [model_name()]
        if args.command in ("implement", "work"):
            models.append(review_model_name())
        for model in models:
            api_key = ModelFactory.required_api_key(model)
            if api_key and not os.getenv(api_key):
                parser.error(f"{api_key} is required. Add it to .env or export it.")
        return args.handler(args)
    except ModelNotFoundError:
        model = model_name()
        parser.error(
            f"Model '{model}' is unavailable. Set WONKA_MODEL to a model "
            "available to the configured provider account."
        )
    except ModelRateLimitError:
        parser.error(
            "Model provider rejected the request. Check rate limits, available "
            "credits, billing settings, and model configuration. Purchase credits "
            "if needed."
        )
    except AnthropicInvalidRequestError as error:
        if "credit balance" in str(error):
            parser.error(
                "Anthropic credit balance is too low. Purchase credits or "
                "upgrade your Anthropic plan."
            )
        parser.error(f"Anthropic rejected the request: {error}")
    except (ModelAuthenticationError, ModelPermissionDeniedError):
        parser.error(
            "The model provider rejected the API key. Check the key of the "
            "configured model in .env."
        )
    except ModelTimeoutError:
        parser.error(
            "The model did not answer within WONKA_MODEL_TIMEOUT_SECONDS. Run "
            "the command again, or raise the limit if it keeps happening."
        )
    except (ModelConnectionError, ModelAPIError) as error:
        parser.error(
            f"The model provider is unavailable: {error}. Run the command "
            "again; `implement` continues from where it stopped."
        )
    except ModelError as error:
        parser.error(f"The model request failed: {error}")
    except StepLimitError:
        parser.error(
            "The agent used all WONKA_MAX_AGENT_STEPS steps before finishing. "
            "Raise it to allow more."
        )
    except (GitError, OSError, ValueError) as error:
        parser.error(str(error))
        return 2


if __name__ == "__main__":
    main()

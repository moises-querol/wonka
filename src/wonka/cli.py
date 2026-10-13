"""Command-line interface for Wonka."""

from __future__ import annotations

import argparse
import os

from dotenv import find_dotenv, load_dotenv
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_anthropic.chat_models import AnthropicInvalidRequestError
from langchain_core.exceptions import ModelNotFoundError, ModelRateLimitError

from wonka.git import GitError
from wonka.implement import command as implement_command
from wonka.models import ModelFactory
from wonka.plan import command as plan_command
from wonka.settings import model_name, review_model_name


def main(argv: list[str] | None = None) -> int:
    """Run the Wonka CLI."""
    load_dotenv(find_dotenv(usecwd=True))
    parser = argparse.ArgumentParser(prog="wonka")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("issue", help="URL of the GitHub issue to plan")
    plan.set_defaults(handler=plan_command.run)
    implement = commands.add_parser("implement")
    implement.add_argument("plan", help="plan.md written by `wonka plan`")
    implement.set_defaults(handler=implement_command.run)
    try:
        args = parser.parse_args(argv)
        models = [model_name()]
        if args.command == "implement":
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
    except ModelCallLimitExceededError:
        parser.error(
            "The agent reached WONKA_MAX_ITERATIONS model decisions before "
            "finishing. Raise it to allow more steps. Partial changes were kept."
        )
    except (GitError, OSError, ValueError) as error:
        parser.error(str(error))
        return 2


if __name__ == "__main__":
    main()

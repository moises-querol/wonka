"""Command-line interface for Wonka."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from importlib.resources import files
from pathlib import Path

from dotenv import find_dotenv, load_dotenv
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain_anthropic.chat_models import AnthropicInvalidRequestError
from langchain_core.exceptions import ModelNotFoundError, ModelRateLimitError
from langchain_core.language_models import BaseChatModel

from wonka.agent import run_implementation
from wonka.models import ModelFactory
from wonka.tools import repository_context


def _prompt(name: str) -> str:
    return files("wonka.prompts").joinpath(name).read_text(encoding="utf-8")


def _response_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        text: list[str] = []
        for block in content:
            if isinstance(block, str):
                text.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                text.append(block["text"])
            else:
                raise ValueError("Model response contains a non-text content block.")
        return "".join(text)
    raise ValueError("Model response does not contain text.")


def _repository_path(value: str) -> Path:
    repository = Path(value).resolve()
    if not repository.is_dir():
        raise ValueError(f"Repository does not exist: {repository}")
    return repository


def _setting(name: str, default: str) -> str:
    """Read a setting, treating an empty value (as in .env.example) as unset."""
    return os.getenv(name) or default


def _model_name() -> str:
    return _setting("WONKA_MODEL", "gpt-5.6-Terra")


def _create_model() -> BaseChatModel:
    return ModelFactory.create(
        _model_name(),
        _setting("WONKA_REASONING_EFFORT", "medium"),
        int(_setting("WONKA_MODEL_TIMEOUT_SECONDS", "120")),
    )


def _plan(args: argparse.Namespace) -> int:
    repository = _repository_path(args.repository)
    design = Path(args.design).read_text(encoding="utf-8")
    model = _create_model()
    response = model.invoke(
        [
            ("system", _prompt("plan.md")),
            (
                "user",
                "Design document:\n"
                f"{design}\n\nRepository context:\n"
                f"{repository_context(repository)}",
            ),
        ]
    )
    directory = Path(tempfile.mkdtemp(prefix="wonka-"))
    (directory / "plan.md").write_text(
        _response_text(response.content), encoding="utf-8"
    )
    (directory / "repository.txt").write_text(str(repository), encoding="utf-8")
    print(directory / "plan.md")
    return 0


def _implement(args: argparse.Namespace) -> int:
    plan_path = Path(args.plan).resolve()
    repository_file = plan_path.parent / "repository.txt"
    repository_value = args.repository or repository_file.read_text(encoding="utf-8")
    repository = _repository_path(repository_value)
    result = run_implementation(
        model=_create_model(),
        system_prompt=_prompt("implement.md"),
        plan=plan_path.read_text(encoding="utf-8"),
        usage_path=plan_path.parent / "usage.json",
        report_path=plan_path.parent / "report.md",
        repository=repository,
        command_timeout=int(_setting("WONKA_COMMAND_TIMEOUT_SECONDS", "300")),
        max_iterations=int(_setting("WONKA_MAX_ITERATIONS", "5")),
    )
    if result.returncode:
        print(result.stdout, file=sys.stderr, end="")
        print(result.stderr, file=sys.stderr, end="")
        return result.returncode
    print("Implementation finished.")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the Wonka CLI."""
    load_dotenv(find_dotenv(usecwd=True))
    parser = argparse.ArgumentParser(prog="wonka")
    commands = parser.add_subparsers(dest="command", required=True)
    plan = commands.add_parser("plan")
    plan.add_argument("design")
    plan.add_argument("--repository", default=".")
    plan.set_defaults(handler=_plan)
    implement = commands.add_parser("implement")
    implement.add_argument("plan")
    implement.add_argument("--repository")
    implement.set_defaults(handler=_implement)
    try:
        args = parser.parse_args(argv)
        model = _model_name()
        api_key = ModelFactory.required_api_key(model)
        if api_key and not os.getenv(api_key):
            parser.error(f"{api_key} is required. Add it to .env or export it.")
        return args.handler(args)
    except ModelNotFoundError:
        model = _model_name()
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
            "The implementation reached WONKA_MAX_ITERATIONS model decisions. "
            "Partial changes were kept."
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
        return 2


if __name__ == "__main__":
    main()

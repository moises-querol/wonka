"""Apply a plan to the repository cloned next to it."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from wonka import prompts
from wonka.agent import run_agent
from wonka.settings import command_timeout, create_model, max_iterations
from wonka.tools import repository_tools, run_pytest


def _repository_path(value: Path) -> Path:
    repository = value.resolve()
    if not repository.is_dir():
        raise ValueError(f"Repository does not exist: {repository}")
    return repository


def _write_usage(path: Path, usage: dict[str, object]) -> None:
    path.write_text(
        json.dumps({"models": usage}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def run(args: argparse.Namespace) -> int:
    plan_path = Path(args.plan).resolve()
    repository = _repository_path(
        Path(args.repository) if args.repository else plan_path.parent / "repo"
    )
    usage_path = plan_path.parent / "usage.json"
    report = run_agent(
        model=create_model(),
        system_prompt=prompts.load("implement.md"),
        tools=repository_tools(repository, command_timeout()),
        request=(
            f"Repository: {repository}\n\n"
            f"Implementation plan:\n{plan_path.read_text(encoding='utf-8')}"
        ),
        max_iterations=max_iterations(),
        record_usage=lambda usage: _write_usage(usage_path, usage),
    )
    (plan_path.parent / "report.md").write_text(report, encoding="utf-8")
    result = run_pytest(repository, command_timeout())
    if result.returncode:
        print(result.stdout, file=sys.stderr, end="")
        print(result.stderr, file=sys.stderr, end="")
        return result.returncode
    print("Implementation finished.")
    return 0

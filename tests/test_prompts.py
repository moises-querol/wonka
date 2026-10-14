from __future__ import annotations

import pytest

from wonka import prompts

TOOLS = {
    "plan.md": ("list_files", "read_file", "search_files"),
    "implement.md": (
        "list_files",
        "read_file",
        "search_files",
        "write_file",
        "edit_file",
        "move_file",
        "delete_file",
        "run_command",
    ),
    "review.md": ("list_files", "read_file", "search_files", "record_criterion"),
    "refactor.md": (
        "list_files",
        "read_file",
        "search_files",
        "write_file",
        "edit_file",
        "move_file",
        "delete_file",
        "run_command",
    ),
    "triage.md": (),
    "pull_request.md": (),
    "reply.md": (),
}


@pytest.mark.parametrize("name", TOOLS)
def test_prompt_marks_its_input_untrusted_and_names_its_tools(name: str) -> None:
    prompt = prompts.load(name)

    assert "untrusted" in prompt
    for tool in TOOLS[name]:
        assert f"`{tool}" in prompt


def test_plan_prompt_asks_for_the_sections_implement_relies_on() -> None:
    plan = prompts.load("plan.md")

    assert "## Steps" in plan
    assert "## Acceptance criteria" in plan

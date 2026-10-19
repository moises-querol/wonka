from __future__ import annotations

from importlib.resources import files
from pathlib import Path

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


PACKAGED = {
    name: files(prompts).joinpath(name).read_text(encoding="utf-8") for name in TOOLS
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


def test_a_prompt_in_the_prompts_folder_replaces_the_packaged_one(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "prompts"
    folder.mkdir()
    (folder / "plan.md").write_text("Plan it my way.", encoding="utf-8")

    assert prompts.load("plan.md") == "Plan it my way."
    assert prompts.load("review.md") == PACKAGED["review.md"]


def test_the_prompts_folder_follows_its_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "elsewhere"
    folder.mkdir()
    (folder / "reply.md").write_text("Reply briefly.", encoding="utf-8")
    monkeypatch.setenv("WONKA_PROMPTS", str(folder))

    assert prompts.load("reply.md") == "Reply briefly."

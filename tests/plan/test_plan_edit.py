from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import (
    ISSUE_URL,
    FakeAgentRuns,
    StoredPlan,
    publish_first,
    read_log,
    verdict,
    writes,
)

from wonka import cli

EDITED = "# Generated plan\n\nAlso add docs.\n"


def use_editor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str, variable: str = "EDITOR"
) -> Path:
    """Make `$EDITOR` a script that runs `body` with the file as `path`; return
    the file where the script records the text it was given."""
    seen = tmp_path / "seen.md"
    script = tmp_path / "editor.py"
    script.write_text(
        "import pathlib, sys\n"
        "path = pathlib.Path(sys.argv[1])\n"
        f"pathlib.Path({str(seen)!r}).write_text(path.read_text())\n" + body,
        encoding="utf-8",
    )
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setenv(variable, f"{sys.executable} {script}")
    return seen


def test_edit_opens_the_stored_plan_and_saves_what_the_editor_left(
    plan: StoredPlan,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = plan.read_text()
    seen = use_editor(monkeypatch, tmp_path, f"path.write_text({EDITED!r})\n")

    assert cli.main(["plan", "--edit", ISSUE_URL]) == 0

    assert seen.read_text(encoding="utf-8") == before
    assert plan.read_text() == EDITED
    assert capsys.readouterr().out == f"Saved the plan of {ISSUE_URL}.\n"


def test_edit_uses_visual_before_editor(
    plan: StoredPlan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_editor(monkeypatch, tmp_path, f"path.write_text({EDITED!r})\n", "VISUAL")
    monkeypatch.setenv("EDITOR", "false")

    assert cli.main(["plan", "--edit", ISSUE_URL]) == 0

    assert plan.read_text() == EDITED


def test_edit_needs_no_model_key(
    plan: StoredPlan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    use_editor(monkeypatch, tmp_path, f"path.write_text({EDITED!r})\n")

    assert cli.main(["plan", "--edit", ISSUE_URL]) == 0


def test_an_unchanged_plan_is_not_saved_again(
    plan: StoredPlan,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = plan.read_text()
    use_editor(monkeypatch, tmp_path, "")

    assert cli.main(["plan", "--edit", ISSUE_URL]) == 0

    assert plan.read_text() == before
    assert capsys.readouterr().out == "The plan is unchanged.\n"


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("path.write_text('changed')\nsys.exit(1)\n", "exited with 1"),
        ("path.write_text('  \\n')\n", "The edited plan is empty"),
    ],
)
def test_a_failed_or_emptied_edit_keeps_the_plan(
    plan: StoredPlan,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    body: str,
    error: str,
) -> None:
    before = plan.read_text()
    use_editor(monkeypatch, tmp_path, body)

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "--edit", ISSUE_URL])

    assert error in capsys.readouterr().err
    assert plan.read_text() == before


def test_an_editor_that_cannot_start_keeps_the_plan(
    plan: StoredPlan,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = plan.read_text()
    monkeypatch.setenv("VISUAL", "/no/such/editor")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "--edit", ISSUE_URL])

    assert "Could not start the editor /no/such/editor" in capsys.readouterr().err
    assert plan.read_text() == before


def test_an_issue_without_a_plan_has_nothing_to_edit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen = use_editor(monkeypatch, tmp_path, "")

    with pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "--edit", ISSUE_URL])

    assert f"{ISSUE_URL} has no plan" in capsys.readouterr().err
    assert not seen.exists()


def test_a_plan_is_not_edited_while_another_process_works_on_the_issue(
    plan: StoredPlan,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seen = use_editor(monkeypatch, tmp_path, "")

    with plan.hold(), pytest.raises(SystemExit, match="2"):
        cli.main(["plan", "--edit", ISSUE_URL])

    assert "Another wonka process" in capsys.readouterr().err
    assert not seen.exists()


def test_an_edited_plan_is_applied_again(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    publish_first(plan, agent_runs)
    use_editor(monkeypatch, tmp_path, f"path.write_text({EDITED!r})\n")
    assert cli.main(["plan", "--edit", ISSUE_URL]) == 0
    agent_runs.script = [writes("README.md", "# Docs\n"), verdict()]

    assert cli.main(["apply", ISSUE_URL]) == 0

    assert "Also add docs." in agent_runs.requests[0]
    assert read_log(plan)["runs"][1]["trigger"] == "plan_updated"

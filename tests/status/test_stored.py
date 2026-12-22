from __future__ import annotations

import json
from pathlib import Path

import pytest
from helpers import ISSUE_URL, configure, write_log

from wonka import cli
from wonka.git import IssueReference
from wonka.store import Lesson, Store, open_store
from wonka.workspace.log import LOG_VERSION


def _store(tmp_path: Path) -> Store:
    return open_store(tmp_path / "workspace")


def _learned(text: str, number: int, repository: str = "widgets") -> Lesson:
    return Lesson(text, "learned", IssueReference("acme", repository, number))


def test_status_of_an_issue_prints_its_log_as_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    log = {"version": LOG_VERSION, "status": "pr_open", "runs": [{"run": 1}]}
    write_log(tmp_path / "workspace" / "acme" / "widgets" / "42", log)

    assert cli.main(["status", ISSUE_URL]) == 0

    assert json.loads(capsys.readouterr().out) == log


def test_status_of_an_issue_needs_no_model_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    write_log(
        tmp_path / "workspace" / "acme" / "widgets" / "42", {"version": 1, "runs": []}
    )

    assert cli.main(["status", ISSUE_URL]) == 0

    assert json.loads(capsys.readouterr().out) == {"version": 1, "runs": []}


def test_status_of_an_issue_wonka_never_took_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit, match="2"):
        cli.main(["status", ISSUE_URL])

    assert f"{ISSUE_URL} has no log" in capsys.readouterr().err


def test_status_of_an_issue_takes_an_issue_on_the_configured_host(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[github]\nurl = "https://ghe.example.com"\n')
    write_log(tmp_path / "workspace" / "acme" / "widgets" / "42", {"version": 1})

    assert cli.main(["status", "https://ghe.example.com/acme/widgets/issues/42"]) == 0
    assert cli.main(["status", "acme/widgets#42"]) == 0
    capsys.readouterr()
    with pytest.raises(SystemExit, match="2"):
        cli.main(["status", ISSUE_URL])

    assert f"Not an issue on https://ghe.example.com: {ISSUE_URL}." in (
        capsys.readouterr().err
    )


def test_status_lessons_prints_each_kind_under_its_heading(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = _store(tmp_path)
    store.add_lessons(
        "acme/widgets", "implement", lambda _: [_learned("- Always a.", 1)]
    )
    store.add_lessons(
        "acme/widgets",
        "review",
        lambda _: [
            _learned("- Never b.", 2, "gadgets"),
            Lesson("- Always c.", "compiled"),
        ],
    )
    store.add_lessons(
        "acme/gadgets", "implement", lambda _: [_learned("- Always d.", 4)]
    )

    assert cli.main(["status", "--lessons", "acme/widgets"]) == 0

    assert capsys.readouterr().out == (
        "Implement lessons:\n- Always a. (#1)\n\n"
        "Review lessons:\n- Never b. (acme/gadgets#2)\n- Always c. (compiled)\n"
    )


def test_status_lessons_leaves_out_a_kind_without_any(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _store(tmp_path).add_lessons(
        "acme/widgets", "review", lambda _: [Lesson("- Never b.", "person")]
    )

    assert cli.main(["status", "--lessons", "acme/widgets"]) == 0

    assert capsys.readouterr().out == "Review lessons:\n- Never b.\n"


def test_status_lessons_says_when_a_repository_has_none(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")

    assert cli.main(["status", "--lessons", "acme/widgets"]) == 0

    assert capsys.readouterr().out == "acme/widgets has no lessons yet.\n"


def test_status_lessons_takes_a_repository_or_its_url_but_not_an_issue(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(["status", "--lessons", "https://github.com/acme/widgets"]) == 0
    assert capsys.readouterr().out == "acme/widgets has no lessons yet.\n"
    with pytest.raises(SystemExit, match="2"):
        cli.main(["status", "--lessons", "acme/widgets#42"])

    assert "Expected <owner>/<repository> or https://github.com/" in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize(
    "argv",
    [
        [ISSUE_URL, "--lessons", "acme/widgets"],
        [ISSUE_URL, "--all"],
        ["--lessons", "acme/widgets", "--all"],
        ["--history", "acme/widgets", "--lessons", "acme/widgets"],
        ["--history", "acme/widgets", "--all"],
    ],
    ids=" ".join,
)
def test_status_names_one_thing_to_show(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit, match="2"):
        cli.main(["status", *argv])

    assert "not allowed with argument" in capsys.readouterr().err


def test_status_lessons_are_text_not_json(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit, match="2"):
        cli.main(["status", "--lessons", "acme/widgets", "--json"])

    assert "--lessons prints text: leave out --json." in capsys.readouterr().err


def test_status_of_an_issue_with_json_prints_the_same_log(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_log(
        tmp_path / "workspace" / "acme" / "widgets" / "42", {"version": 1, "runs": []}
    )

    assert cli.main(["status", ISSUE_URL, "--json"]) == 0

    assert json.loads(capsys.readouterr().out) == {"version": 1, "runs": []}

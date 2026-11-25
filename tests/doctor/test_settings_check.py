"""What `wonka doctor <url>` says of a repository's `.wonka.yaml`."""

from __future__ import annotations

import pytest
from fake_github import FakeGitHub
from helpers import ISSUE_URL, check_lines, configure

from wonka import cli
from wonka.doctor import repository

FILE = ("acme/widgets", ".wonka.yaml", "main")


def test_doctor_prints_the_settings_the_file_resolves_to_with_sources(
    diagnostics: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("[github]\nsquash = false\n")
    monkeypatch.setattr(repository, "remote_has_branch", lambda *args, **kwargs: True)
    diagnostics.repository_contents[FILE] = (
        b"version: 1\npull_requests:\n  draft: never\n  base_branch: develop\n"
    )
    diagnostics.repository_contents[("acme/widgets", "uv.lock", "develop")] = (
        b'[[package]]\nname = "pytest"\nversion = "8.0.0"\n'
    )

    assert cli.main(["doctor", ISSUE_URL]) == 0

    output = capsys.readouterr().out
    (line,) = check_lines(output, "repository settings")
    assert line.startswith("[PASS] repository settings: .wonka.yaml ")
    assert "pull_requests.draft = never (repository)" in line
    assert "pull_requests.squash = false (config)" in line
    assert "merging.auto_merge = never (default)" in line
    # The file's base branch is the one the later checks read.
    assert "[PASS] base branch present: base branch develop exists" in output


def test_doctor_without_a_file_prints_the_operators_settings(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["doctor", ISSUE_URL]) == 0

    (line,) = check_lines(capsys.readouterr().out, "repository settings")
    assert line.startswith("[PASS] repository settings: no .wonka.yaml; ")


def test_doctor_fails_on_an_invalid_file_naming_its_errors(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    diagnostics.repository_contents[FILE] = b"version: 1\nbudget: {}\n"

    assert cli.main(["doctor", ISSUE_URL]) == 1

    (line,) = check_lines(capsys.readouterr().out, "repository settings")
    assert line.startswith(
        "[FAIL] repository settings: .wonka.yaml: budget: is the operator's to set"
    )
    assert "steps use the operator's settings until it is fixed" in line


def test_doctor_refuses_a_linked_file(
    diagnostics: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    diagnostics.repository_contents[FILE] = b"version: 1\n"
    diagnostics.links.add(".wonka.yaml")

    assert cli.main(["doctor", ISSUE_URL]) == 1

    (line,) = check_lines(capsys.readouterr().out, "repository settings")
    assert "is a symbolic link, which Wonka never follows" in line

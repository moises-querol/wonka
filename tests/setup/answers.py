"""Answers scripted for setup's questions, and the lines of the files it writes."""

from __future__ import annotations

import getpass
from pathlib import Path

import pytest


def scripted(
    monkeypatch: pytest.MonkeyPatch,
    answers: list[str],
    secrets: list[str] | None = None,
) -> list[str]:
    """Feed `answers` to `input()` and `secrets` to `getpass`; record prompts.

    A question left without an answer fails the test at that question.
    """
    questions: list[str] = []
    queue = list(answers)
    secret_queue = list(secrets or [])

    def ask(prompt: str) -> str:
        questions.append(prompt)
        if not queue:
            raise AssertionError(f"setup asked {prompt!r} with no scripted answer left")
        return queue.pop(0)

    def secret(prompt: str) -> str:
        questions.append(prompt)
        return secret_queue.pop(0) if secret_queue else ""

    monkeypatch.setattr("builtins.input", ask)
    monkeypatch.setattr(getpass, "getpass", secret)
    return questions


def lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()

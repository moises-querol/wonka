"""The questions setup asks: arrow-key menus on a terminal, plain lines otherwise."""

from __future__ import annotations

import getpass
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import questionary

OTHER = "Other…"


class InputEndedError(ValueError):
    """Standard input ended before setup asked its last question."""


@dataclass(frozen=True)
class Option:
    """One answer to choose, with a line saying what it means."""

    value: str
    description: str = ""


class Prompts(Protocol):
    def text(self, question: str, default: str = "", valid: str = r".*") -> str:
        """Ask until the answer matches the regular expression `valid`."""
        ...

    def secret(self, question: str) -> str:
        """Ask without echoing the answer."""
        ...

    def confirm(self, question: str, default: bool = False) -> bool: ...

    def select(self, question: str, options: Sequence[Option], default: str) -> str:
        """Ask for one of `options`, starting at `default`."""
        ...

    def choose_many(
        self, question: str, options: Sequence[str], valid: str
    ) -> list[str]:
        """Ask for any of `options`, or other answers that match `valid`."""
        ...


class Menus:
    """Arrow-key menus, for a terminal.

    `context` reaches each prompt, so a test can give it a pipe for input.
    Ctrl+C raises `KeyboardInterrupt`.
    """

    def __init__(self, **context: Any) -> None:
        self.context = context

    def text(self, question: str, default: str = "", valid: str = r".*") -> str:
        def check(answer: str) -> bool | str:
            return bool(re.fullmatch(valid, answer.strip())) or "Not valid here."

        answer = questionary.text(
            question, default=default, validate=check, **self.context
        ).unsafe_ask()
        return answer.strip()

    def secret(self, question: str) -> str:
        return questionary.password(question, **self.context).unsafe_ask().strip()

    def confirm(self, question: str, default: bool = False) -> bool:
        return questionary.confirm(
            question, default=default, **self.context
        ).unsafe_ask()

    def select(self, question: str, options: Sequence[Option], default: str) -> str:
        choices = [
            questionary.Choice(
                option.value, option.value, description=option.description or None
            )
            for option in options
        ]
        return questionary.select(
            question, choices, default=default, **self.context
        ).unsafe_ask()

    def choose_many(
        self, question: str, options: Sequence[str], valid: str
    ) -> list[str]:
        typed = rf"(\s*{valid})*\s*"
        if not options:
            return self.text(f"{question}, separated by spaces", valid=typed).split()
        chosen: list[str] = questionary.checkbox(
            question, [*options, OTHER], **self.context
        ).unsafe_ask()
        if OTHER not in chosen:
            return chosen
        chosen.remove(OTHER)
        others = self.text("Others, separated by spaces", valid=typed).split()
        return [*chosen, *(other for other in others if other not in chosen)]


class Lines:
    """Plain questions read from standard input, for anything but a terminal.

    An empty answer keeps the default shown in brackets, and a choice is
    given by name or by number.
    """

    def _ask(self, question: str, default: str = "") -> str:
        suffix = f" [{default}]" if default else ""
        try:
            return input(f"{question}{suffix}: ").strip() or default
        except EOFError:
            raise InputEndedError(
                "Standard input ended before setup finished. Run `wonka setup` on "
                "a terminal, or give the answers with --non-interactive."
            ) from None

    def text(self, question: str, default: str = "", valid: str = r".*") -> str:
        while not re.fullmatch(valid, answer := self._ask(question, default)):
            print(f"{answer!r} is not valid here.")
        return answer

    def secret(self, question: str) -> str:
        return getpass.getpass(f"{question}: ").strip()

    def confirm(self, question: str, default: bool = False) -> bool:
        answer = self._ask(f"{question} [yes/no]", "yes" if default else "no")
        return answer.lower().startswith("y")

    def select(self, question: str, options: Sequence[Option], default: str) -> str:
        values = [option.value for option in options]
        print(", ".join(f"{index} {value}" for index, value in enumerate(values, 1)))
        while True:
            answer = self._ask(question, default).lower()
            if answer.isdigit() and 1 <= int(answer) <= len(values):
                return values[int(answer) - 1]
            if answer in values:
                return answer
            print(f"Choose one of: {', '.join(values)}.")

    def choose_many(
        self, question: str, options: Sequence[str], valid: str
    ) -> list[str]:
        if options:
            print(", ".join(f"{index} {name}" for index, name in enumerate(options, 1)))
        while True:
            answers = self._ask(f"{question}, separated by spaces").split()
            chosen = [
                options[int(answer) - 1]
                if answer.isdigit() and 1 <= int(answer) <= len(options)
                else answer
                for answer in answers
            ]
            wrong = [answer for answer in chosen if not re.fullmatch(valid, answer)]
            if not wrong:
                return list(dict.fromkeys(chosen))
            print(f"Not valid here: {', '.join(wrong)}.")


def terminal() -> bool:
    """Whether setup may ask questions: its standard input is a terminal."""
    return sys.stdin.isatty()


def prompts() -> Prompts:
    """Arrow-key menus on a terminal, plain lines when either end is piped."""
    return Menus() if terminal() and sys.stdout.isatty() else Lines()


def confirm(question: str, default: bool = False) -> bool:
    return prompts().confirm(question, default)

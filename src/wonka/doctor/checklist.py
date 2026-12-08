"""The doctor's checklist: every check's result, kept instead of stopping."""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from wonka.redact import redact

logger = logging.getLogger(__name__)


class State(Enum):
    PASS = "PASS"  # noqa: S105 - checklist status, not a credential
    FAIL = "FAIL"
    NOT_VERIFIED = "NOT VERIFIED"
    # Worth a look, but Wonka can still work.
    WARN = "WARN"


@dataclass(frozen=True)
class Result:
    state: State
    name: str
    detail: str


class Checklist:
    """Collect every result instead of stopping at the first failed check.

    Each result is printed as it comes, unless `echo` is False.
    """

    def __init__(self, *, echo: bool = True) -> None:
        self.results: list[Result] = []
        self.echo = echo

    def add(self, state: State, name: str, detail: str) -> None:
        result = Result(state, name, redact(detail))
        self.results.append(result)
        if self.echo:
            print(f"[{result.state.value}] {result.name}: {result.detail}")
        logger.debug("%s: %s", result.name, result.detail)

    def run(self, name: str, check: Callable[[], str], permission: str) -> None:
        try:
            self.add(State.PASS, name, check())
        except Exception as error:  # one broken check must not hide later ones
            # Tracebacks can repeat a remote credential; only log redacted text.
            logger.debug("%s failed: %s", name, redact(str(error)))
            self.add(State.FAIL, name, f"{str(error).rstrip('.')}. {permission}")

    @property
    def failed(self) -> bool:
        return any(result.state is State.FAIL for result in self.results)

    def summary(self) -> str:
        counts = Counter(result.state for result in self.results)
        warned = f", {counts[State.WARN]} warned" if counts[State.WARN] else ""
        return (
            f"{counts[State.PASS]} passed, {counts[State.FAIL]} failed, "
            f"{counts[State.NOT_VERIFIED]} not verified{warned}"
        )

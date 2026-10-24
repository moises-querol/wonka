from __future__ import annotations

import io

from helpers import Terminal

from wonka.spinner import Spinner


def test_spinner_draws_the_label_and_clears_its_line_on_a_terminal() -> None:
    terminal = Terminal()

    with Spinner("plan agent: thinking", terminal) as spinner:
        spinner.start()

    assert terminal.getvalue().startswith("\r⠋ plan agent: thinking 0s")
    assert terminal.getvalue().endswith("\r\x1b[K")


def test_spinner_writes_nothing_when_output_is_not_a_terminal() -> None:
    piped = io.StringIO()

    with Spinner("plan agent: thinking", piped) as spinner:
        spinner.start()

    assert piped.getvalue() == ""


def test_spinner_can_start_again_after_it_stopped() -> None:
    terminal = Terminal()
    spinner = Spinner("thinking", terminal)

    spinner.start()
    spinner.stop()
    spinner.start()
    spinner.stop()

    assert terminal.getvalue().count("\r\x1b[K") == 2

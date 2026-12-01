"""Let a person edit a text in their editor."""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from pathlib import Path

# The editor when neither `VISUAL` nor `EDITOR` names one.
DEFAULT_EDITOR = "vi"


def editor_command() -> list[str]:
    """The editor `VISUAL` or `EDITOR` names, with its arguments."""
    configured = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    return shlex.split(configured or DEFAULT_EDITOR)


def edit_text(text: str, prefix: str) -> str:
    """Return `text` as the person left it once their editor closes.

    It is edited in a temporary Markdown file, deleted afterwards. Raises
    `ValueError` when the editor cannot start or exits with a failure.
    """
    with tempfile.TemporaryDirectory(prefix=prefix) as folder:
        path = Path(folder) / "plan.md"
        path.write_text(text, encoding="utf-8")
        command = [*editor_command(), str(path)]
        try:
            result = subprocess.run(command, check=False)  # noqa: S603
        except OSError as error:
            raise ValueError(
                f"Could not start the editor {command[0]}: {error}"
            ) from error
        if result.returncode:
            raise ValueError(
                f"The editor {command[0]} exited with {result.returncode}, so "
                "nothing was saved."
            )
        return path.read_text(encoding="utf-8")

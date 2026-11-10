"""Pause `work` while a model provider's account is out of credit.

A pass that ends out of credit records the refused model in the workspace.
Each later pass first asks that model for a short answer, and stops before it
touches any issue while the provider still refuses for lack of credit.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from wonka.models import ModelFactory, ModelSettings, is_out_of_credit, spent_model
from wonka.settings import model_settings, workspace_root

OUTAGE_FILE = "out_of_credit.json"
_CHECK_REQUEST = "Reply with the word OK and nothing else."


def _outage_path() -> Path:
    return workspace_root() / OUTAGE_FILE


def record_outage(error: BaseException) -> None:
    """Record the model `error` says ran out, unless an outage is under way."""
    label = spent_model(error)
    path = _outage_path()
    if label is None or path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    since = datetime.now(UTC).isoformat(timespec="seconds")
    outage = {"model": label, "since": since}
    path.write_text(json.dumps(outage, indent=2) + "\n", encoding="utf-8")


def _read_outage() -> dict[str, str] | None:
    try:
        outage = json.loads(_outage_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(outage, dict) or not all(
        isinstance(outage.get(key), str) for key in ("model", "since")
    ):
        return None
    return outage


def _checked_model(label: str) -> ModelSettings | None:
    """The configured model to check with: the one that ran out, else another
    one of its provider; None once no role runs on that provider."""
    configured = list(model_settings().values())
    provider = label.split(":", 1)[0]
    return next(
        (model for model in configured if model.label == label),
        next((model for model in configured if model.provider.name == provider), None),
    )


def paused() -> bool:
    """Whether an outage holds back this pass; print so when it does.

    The outage ends once its provider answers, fails for another reason, or no
    longer runs any role.
    """
    outage = _read_outage()
    if outage is None:
        return False
    model = _checked_model(outage["model"])
    if model is not None:
        try:
            ModelFactory.create(replace(model, max_retries=0)).invoke(_CHECK_REQUEST)
        except Exception as error:
            if is_out_of_credit(error):
                print(
                    f"Paused: the provider account of {model.label} is out of "
                    f"credit since {outage['since']}, so no issue was touched. "
                    "Top up its balance or switch to another model in the config "
                    "file; the next `wonka work` goes on by itself."
                )
                return True
    _outage_path().unlink(missing_ok=True)
    return False

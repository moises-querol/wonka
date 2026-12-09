"""Pause `work` and `serve` while a model provider's account is out of credit.

A pass or step that ends out of credit records the refused model in the
workspace, one outage per model. Each later one first asks each such model
for a short answer, and stops before it touches any issue while a provider
still refuses for lack of credit.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime

from wonka.models import ModelFactory, is_out_of_credit, spent_model
from wonka.providers import ModelSettings
from wonka.settings import model_settings, workspace_store
from wonka.store import Outage

_CHECK_REQUEST = "Reply with the word OK and nothing else."


@contextmanager
def recording_outage() -> Iterator[None]:
    """Record an outage when the block fails because a model ran out of credit."""
    try:
        yield
    except Exception as error:
        _record_outage(error)
        raise


def _record_outage(error: BaseException) -> None:
    """Record the model `error` says ran out, unless its outage is under way."""
    label = spent_model(error)
    if label is None:
        return
    since = datetime.now(UTC).isoformat(timespec="seconds")
    detail = str(error) or type(error).__name__
    workspace_store().record_outage(Outage(label, since, "out_of_credit", detail))


def _checked_model(label: str) -> ModelSettings | None:
    """The configured model to check with: the one that ran out, else another
    one of its provider; None once no role runs on that provider."""
    configured = list(model_settings().values())
    provider = label.split(":", 1)[0]
    return next(
        (model for model in configured if model.label == label),
        next((model for model in configured if model.provider.name == provider), None),
    )


def pause_reason() -> str | None:
    """Why an outage of credit holds back this pass or step, or None.

    A model's outage ends once its provider answers, fails for another
    reason, or no longer runs any role.
    """
    store = workspace_store()
    for outage in store.outages():
        if outage.reason != "out_of_credit":
            continue
        model = _checked_model(outage.model)
        if model and _still_spent(model):
            return (
                f"Paused: the provider account of {model.label} is out of credit "
                f"since {outage.since}, so no issue was touched. Top up its "
                "balance or switch to another model in the config file; the "
                "next `wonka work` or webhook delivery goes on by itself."
            )
        store.end_outage(outage.model)
    return None


def _still_spent(model: ModelSettings) -> bool:
    """Whether the provider still refuses a short request for lack of credit."""
    try:
        ModelFactory.create(replace(model, max_retries=0)).invoke(_CHECK_REQUEST)
    except Exception as error:
        return is_out_of_credit(error)
    return False

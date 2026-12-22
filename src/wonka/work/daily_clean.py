"""Run the clean-up of `wonka clean` from a `work` pass, at most once a day."""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta

from wonka.clean import retention
from wonka.clean.command import clean
from wonka.output import within
from wonka.store import Store

logger = logging.getLogger(__name__)

# How long after a clean-up, by `work` or by `wonka clean`, the next one is due.
CLEAN_INTERVAL = timedelta(hours=24)
# What each line the clean-up logs inside `work` is marked with.
CLEAN_UP = "clean-up"


def clean_when_due(store: Store) -> None:
    """Clean up as `wonka clean` does, unless one started in `CLEAN_INTERVAL`.

    It runs in the pass's process, so what keeps passes apart, systemd's
    oneshot unit or cron's `flock`, holds until it ends, and each line it
    logs is marked with `CLEAN_UP`. A clean-up that fails is
    printed and fails neither the pass nor its issues; its time was kept as
    it started, so it runs again a day later, not on every pass.
    """
    last = store.last_clean()
    if last is not None and retention.now() - datetime.fromisoformat(last) < (
        CLEAN_INTERVAL
    ):
        return
    with within(CLEAN_UP):
        try:
            store.record_clean(retention.now())
            clean(purge=False)
        except Exception as error:  # a failed clean-up must not fail the pass
            logger.debug("The daily clean-up failed", exc_info=True)
            print(
                f"The daily clean-up failed, and runs again in a day: "
                f"{error or type(error).__name__}",
                file=sys.stderr,
            )

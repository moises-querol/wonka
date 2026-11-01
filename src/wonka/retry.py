"""How long to wait before retrying a request to a third party."""

from __future__ import annotations

import random

RETRIES = 3
_FIRST_DELAY = 2
_MAX_DELAY = 30
# GitHub asks clients that hit a rate limit to wait at least a minute.
_RATE_LIMIT_DELAY = 60
_RATE_LIMIT_MAX_DELAY = 120


def backoff(retry: int, first: int = _FIRST_DELAY, most: int = _MAX_DELAY) -> float:
    """Seconds to wait before a retry, the first being 1.

    The longest wait doubles from `first` up to `most`. The wait is random in
    its upper half, so workers that failed together do not retry together.
    """
    longest = min(first * 2 ** (retry - 1), most)
    # The jitter spreads out retries; it protects no secret.
    return random.uniform(longest / 2, longest)  # noqa: S311


def rate_limit_backoff(retry: int) -> float:
    """Seconds to wait before a retry of a request refused by a rate limit."""
    return backoff(retry, _RATE_LIMIT_DELAY, _RATE_LIMIT_MAX_DELAY)

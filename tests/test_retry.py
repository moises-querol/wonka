from __future__ import annotations

from wonka.retry import backoff, rate_limit_backoff


def test_waits_grow_up_to_the_most_and_vary_in_their_upper_half() -> None:
    for retry, longest in [(1, 2), (2, 4), (3, 8), (6, 30), (9, 30)]:
        waits = [backoff(retry) for _ in range(50)]
        assert all(longest / 2 <= wait <= longest for wait in waits)
        assert len(set(waits)) > 1


def test_a_rate_limit_waits_at_least_half_a_minute() -> None:
    assert all(30 <= rate_limit_backoff(1) <= 60 for _ in range(50))
    assert all(60 <= rate_limit_backoff(5) <= 120 for _ in range(50))

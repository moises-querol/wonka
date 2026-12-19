"""The base score of a CVSS v3 vector, as FIRST's specification calculates it."""

from __future__ import annotations

from math import prod

_WEIGHTS = {
    "AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2},
    "AC": {"L": 0.77, "H": 0.44},
    "PR": {"N": 0.85, "L": 0.62, "H": 0.27},
    "UI": {"N": 0.85, "R": 0.62},
    "C": {"H": 0.56, "L": 0.22, "N": 0.0},
    "I": {"H": 0.56, "L": 0.22, "N": 0.0},
    "A": {"H": 0.56, "L": 0.22, "N": 0.0},
}
# Privileges weigh more when the scope changes.
_CHANGED_PRIVILEGES = {"N": 0.85, "L": 0.68, "H": 0.5}


def base_score(vector: str) -> float:
    """Return the score, 0.0 to 10.0; raise `ValueError` when it has none.

    Temporal and environmental metrics are allowed and do not count.
    """
    prefix, *parts = vector.split("/")
    metrics = dict(part.split(":", 1) for part in parts if ":" in part)
    if (
        prefix not in ("CVSS:3.0", "CVSS:3.1")
        or len(metrics) != len(parts)
        or metrics.get("S") not in ("U", "C")
        or any(metrics.get(name) not in known for name, known in _WEIGHTS.items())
    ):
        raise ValueError("not a CVSS v3 vector")
    weights = {name: known[metrics[name]] for name, known in _WEIGHTS.items()}
    changed = metrics["S"] == "C"
    if changed:
        weights["PR"] = _CHANGED_PRIVILEGES[metrics["PR"]]
    lost = 1 - prod(1 - weights[name] for name in ("C", "I", "A"))
    if changed:
        impact = 7.52 * (lost - 0.029) - 3.25 * (lost - 0.02) ** 15
    else:
        impact = 6.42 * lost
    if impact <= 0:
        return 0.0
    exploitability = 8.22 * prod(weights[name] for name in ("AV", "AC", "PR", "UI"))
    total = impact + exploitability
    return _round_up(min(total * 1.08 if changed else total, 10))


def _round_up(score: float) -> float:
    """Round up to one decimal, on integers so that no float error adds 0.1."""
    scaled = round(score * 100_000)
    return -(-scaled // 10_000) / 10

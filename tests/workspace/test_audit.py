from __future__ import annotations

import json
from typing import cast

from wonka.workspace.audit import audit_log
from wonka.workspace.log import Log


def test_only_the_latest_review_keeps_its_met_verdicts_in_the_audit_log() -> None:
    def review(*verdicts: tuple[str, bool]) -> dict[str, object]:
        return {
            "tool_calls": [],
            "criteria": [
                {"criterion": name, "met": met, "evidence": "seen"}
                for name, met in verdicts
            ],
            "passed": all(met for _, met in verdicts),
        }

    log = cast(
        Log,
        {
            "runs": [
                {
                    "run": 1,
                    "trigger": "plan",
                    "rounds": [
                        {
                            "round": 1,
                            "review": review(("Docs", False), ("Tests", True)),
                        },
                        {"round": 2, "review": None},
                    ],
                    "refactor": {
                        "round": "refactor",
                        "outcome": "applied",
                        "review": review(("Docs", True), ("Tests", True)),
                    },
                }
            ]
        },
    )

    rounds = json.loads(audit_log(log))["rounds"]

    assert [item.get("review", {}).get("criteria") for item in rounds] == [
        [{"criterion": "Docs", "met": False, "evidence": "seen"}],
        None,
        [
            {"criterion": "Docs", "met": True, "evidence": "seen"},
            {"criterion": "Tests", "met": True, "evidence": "seen"},
        ],
    ]


def test_audit_log_drops_the_oldest_rounds_when_it_is_too_long() -> None:
    log = cast(
        Log,
        {
            "runs": [
                {
                    "run": 1,
                    "trigger": "plan",
                    "rounds": [
                        {"round": number, "input": "plan", "report": "x" * 400}
                        for number in (1, 2, 3)
                    ],
                },
                {"run": 2, "trigger": "resume", "rounds": []},
            ]
        },
    )

    assert audit_log(cast(Log, {"runs": []})) == ""
    assert len(json.loads(audit_log(log))["rounds"]) == 3

    trimmed = json.loads(audit_log(log, max_chars=1200))
    assert trimmed["earlier_rounds_omitted"] == 1
    assert [item["round"] for item in trimmed["rounds"]] == [2, 3]

    latest = json.loads(audit_log(log, max_chars=10))
    assert [item["round"] for item in latest["rounds"]] == [3]
    assert "usage" not in latest["rounds"][0]


def test_the_audit_log_carries_no_step_times() -> None:
    times = {"started_at": "t0", "finished_at": "t1"}
    log = cast(
        Log,
        {
            "runs": [
                {
                    "run": 1,
                    "trigger": "conflicts",
                    **times,
                    "rebase": [
                        {
                            "commit": "abc",
                            "subject": "feat: x",
                            "files": ["a.py"],
                            "attempt": 1,
                            "tool_calls": [],
                            "report": "Merged.",
                            "resolved": True,
                            **times,
                        }
                    ],
                    "rounds": [
                        {
                            "round": 1,
                            "input": "plan",
                            "tool_calls": [],
                            "report": "Done.",
                            "tests": {"exit_code": 0, "output_tail": "", **times},
                            "review": {
                                "tool_calls": [],
                                "criteria": [],
                                "passed": True,
                                **times,
                            },
                            **times,
                        }
                    ],
                    "refactor": {
                        "round": "refactor",
                        "input": "refactor",
                        "outcome": "nothing",
                        "tests": None,
                        "review": None,
                        **times,
                    },
                    "model_calls": [{"purpose": "commit", **times}],
                }
            ]
        },
    )

    history = audit_log(log)

    assert "_at" not in history
    assert json.loads(history)["rounds"][1]["tests"] == {
        "exit_code": 0,
        "output_tail": "",
    }


def test_the_audit_log_leaves_out_each_agent_s_model_requests() -> None:
    measured = {"requests": [{"input": 5, "seconds": 1.0}], "retries": 1}
    log = cast(
        Log,
        {
            "runs": [
                {
                    "run": 1,
                    "trigger": "plan",
                    "rounds": [
                        {
                            "round": 1,
                            **measured,
                            "review": {
                                "tool_calls": [],
                                "criteria": [],
                                "passed": True,
                                **measured,
                            },
                        },
                    ],
                }
            ]
        },
    )

    history = audit_log(log)

    assert '"round": 1' in history
    assert "requests" not in history
    assert "retries" not in history

"""The generated store of `scripts/store_scale.py` and its report."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from wonka.store import DATABASE, schema

_SCRIPT = Path(__file__).parents[2] / "scripts" / "store_scale.py"
_spec = importlib.util.spec_from_file_location("store_scale", _SCRIPT)
assert _spec is not None
assert _spec.loader is not None
store_scale = importlib.util.module_from_spec(_spec)
# Dataclasses look their module up by name while the script runs.
sys.modules[_spec.name] = store_scale
_spec.loader.exec_module(store_scale)

NOW = datetime(2026, 12, 17, 12, tzinfo=UTC)
SHAPE = store_scale.Shape(
    pull_requests_per_day=20,
    log_days=10,
    history_days=30,
    repositories=4,
    unfinished_days=2.0,
    log_bytes=10,
    run_bytes=10,
    plan_bytes=10,
)

# The reads that select issues, by the command that runs each.
SELECTIONS = (
    "filed_piece issue not filed",
    "filed_piece filed piece",
    "status unfinished issues",
    "clean selection",
    "drop_caches busiest repository",
)


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, int]]:
    workspace = tmp_path_factory.mktemp("scale") / "workspace"
    return workspace, store_scale.build(workspace, SHAPE, NOW)


def _query(workspace: Path, sql: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(workspace / DATABASE)) as connection:
        return connection.execute(sql).fetchall()


def test_the_store_is_at_the_head_revision(
    built: tuple[Path, dict[str, int]],
) -> None:
    workspace, _ = built
    assert _query(workspace, "SELECT version_num FROM alembic_version") == [
        (schema.head(),)
    ]


def test_the_rows_are_as_many_as_the_volume_makes(
    built: tuple[Path, dict[str, int]],
) -> None:
    workspace, counts = built
    logged = 20 * 10
    unfinished = 20 * 2
    assert counts["issues"] == logged + unfinished
    assert counts["history"] == 20 * 30 * SHAPE.models
    assert _query(workspace, "SELECT COUNT(*) FROM issues") == [(counts["issues"],)]
    assert _query(workspace, "SELECT COUNT(*) FROM history") == [(counts["history"],)]
    assert _query(workspace, "SELECT COUNT(*) FROM runs") == [(counts["runs"],)]
    assert _query(workspace, "SELECT COUNT(*) FROM pull_requests") == [
        (counts["pull_requests"],)
    ]
    assert _query(workspace, "SELECT COUNT(*) FROM repositories") == [(4,)]


def test_the_proportions_hold(built: tuple[Path, dict[str, int]]) -> None:
    workspace, counts = built
    assert _query(
        workspace, "SELECT COUNT(*) FROM issues WHERE finished_at IS NULL"
    ) == [(40,)]
    # The stored columns are computed from the generated logs.
    assert _query(
        workspace, "SELECT COUNT(*) FROM issues WHERE waiting IS NOT NULL"
    ) == [(int(40 * SHAPE.waiting_share),)]
    assert counts["waiting"] == int(40 * SHAPE.waiting_share)
    statuses = dict(
        _query(
            workspace,
            "SELECT status, COUNT(*) FROM issues WHERE finished_at IS NOT NULL "
            "GROUP BY status",
        )
    )
    assert statuses == {"merged": 180, "closed": 20}
    assert _query(
        workspace,
        "SELECT COUNT(*) FROM issues WHERE status = 'merged' AND pull_request IS NULL",
    ) == [(0,)]
    assert counts["runs"] / counts["issues"] == pytest.approx(SHAPE.runs, rel=0.1)
    # The first repository is the busiest, the last the quietest.
    per_repository = [
        count
        for _, count in _query(
            workspace,
            "SELECT repository_id, COUNT(*) FROM issues GROUP BY 1 ORDER BY 1",
        )
    ]
    assert per_repository == sorted(per_repository, reverse=True)


def test_unfinished_issues_are_newer_than_the_unfinished_days(
    built: tuple[Path, dict[str, int]],
) -> None:
    workspace, _ = built
    [(oldest,)] = _query(
        workspace, "SELECT MIN(updated_at) FROM issues WHERE finished_at IS NULL"
    )
    assert datetime.fromisoformat(str(oldest)) > NOW.replace(day=15)


def test_a_build_into_a_folder_with_a_store_is_refused(
    built: tuple[Path, dict[str, int]],
) -> None:
    workspace, _ = built
    with pytest.raises(ValueError, match=str(workspace / DATABASE)):
        store_scale.build(workspace, SHAPE, NOW)


def test_the_report_times_every_read_and_plans_its_statements(
    tmp_path: Path,
) -> None:
    workspace = tmp_path / "workspace"
    store_scale.build(workspace, SHAPE, NOW)

    report = store_scale.measure(workspace, calls=1)
    written = store_scale.write_report(report, tmp_path / "reports")

    assert written.name.startswith("store-scale-")
    assert written.name.endswith(f"-{report['commit']}.json")
    assert json.loads(written.read_text()) == report
    assert (
        report["shape"]
        == json.loads((workspace / store_scale.SHAPE_FILE).read_text())["shape"]
    )
    busiest, quietest = "acme/repository-0", f"acme/repository-{SHAPE.repositories - 1}"
    keys = [f"{key.size} {key.model} python" for key in store_scale._keys(SHAPE)]
    history = [
        *(
            f"Store.project_history {slug} {key}"
            for slug in (busiest, quietest)
            for key in keys
        ),
        *(f"Store.owner_history {key}" for key in keys),
        f"Store.history {busiest}",
    ]
    assert len(keys) == 4 * SHAPE.models
    assert set(report["timings"]) == {
        "save_log new issue",
        "save_log existing issue",
        *history,
        *SELECTIONS,
    }
    for name, timing in report["timings"].items():
        assert timing["statements"], name
        for statement in timing["statements"]:
            # A write of given values reads nothing, so it has no plan.
            if statement["sql"].startswith(("SELECT", "WITH")):
                assert statement["plan"], statement["sql"]
            assert set(statement["scans"]) <= set(statement["plan"])
    # Each history read walks its index and stops: no scan of it, no sort. An
    # owner's read may scan `repositories`, all of whose rows are its own.
    for name in history:
        reads = [
            statement
            for statement in report["timings"][name]["statements"]
            if "FROM history" in statement["sql"]
        ]
        assert reads, name
        for statement in reads:
            assert not any(
                step.startswith("SCAN history") for step in statement["scans"]
            ), name
            assert not any("TEMP B-TREE" in step for step in statement["plan"]), name
    assert report["rows"]["issues"] >= 240
    assert {"issues", "runs", "history"} <= set(report["sizes"])
    # The caches it made to time their clean-up are gone with their folder.
    assert not (workspace / "acme").exists()


def test_a_store_is_measured_again_with_the_same_split(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    store_scale.build(workspace, SHAPE, NOW)

    for _ in range(2):
        store_scale.measure(workspace, calls=1)

    parent = store_scale._SPLIT_PARENT
    assert _query(
        workspace,
        "SELECT child.number, parent.number FROM issues AS child "
        "JOIN issues AS parent ON parent.id = child.parent_id",
    ) == [(parent + 1, parent)]

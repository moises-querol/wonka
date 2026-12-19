"""Build a store of a team's volume, then time the reads that grow with it.

The store is built at the head schema straight in SQL, not through
`save_log` once per issue, so a year of 4,000 pull requests a day builds in
minutes. Its rows are as many as that volume makes; its texts are shorter
than real ones, which `Shape` states with every other proportion. Then the
dashboard API, `save_log`, and the estimate's history reads are timed on it:
each key read for the busiest and the quietest repository and for the owner,
then every figure of the busiest repository. The report records each call's
timings, the plan of every statement it ran, and the size of each table and
index:

    python scripts/store_scale.py build <workspace> [--pull-requests-per-day N]
        [--log-days N] [--history-days N] [--repositories N]
    python scripts/store_scale.py measure <workspace> [--calls N]

`build` takes an empty or missing folder. `measure` writes its report as
`reports/store-scale-<time>-<commit>.json`.
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import statistics
import subprocess
import sys
import time
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, fields
from datetime import UTC, datetime, timedelta
from itertools import accumulate
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from wonka.dashboard.app import create_app
from wonka.estimate.figures import SAMPLE, History
from wonka.git import GITHUB_COM, IssueReference
from wonka.plan.document import encode_plan
from wonka.store import DATABASE, HistoryKey, history_rows, schema
from wonka.store.sqlite import SQLiteStore
from wonka.workspace.log import LOG_VERSION

ROOT = Path(__file__).resolve().parents[1]
REPORTS = ROOT / "reports"
# The build's shape and moment, beside the database, for `measure`.
SHAPE_FILE = "store-scale.json"
_DAY = 86400
_BATCH = 5000


@dataclass(frozen=True)
class Shape:
    """What a generated store holds: its volume, then its proportions.

    Every finished issue is one pull request merged or closed; the counts and
    weights below come from one team's store, or are stated guesses.
    """

    pull_requests_per_day: int = 4000
    log_days: int = 365
    history_days: int = 365
    repositories: int = 50
    owner: str = "acme"
    # The unfinished issues are this many days of pull requests.
    unfinished_days: float = 2.0
    # Of the unfinished issues, those waiting for a person.
    waiting_share: float = 0.4
    # Of the issues neither merged, opened as `pr_open`, nor new or planned,
    # those with a pull request.
    pull_request_share: float = 0.8
    # Runs of an issue go from 1 to `2 * runs - 1`, so they average `runs`.
    runs: int = 9
    # History rows of each finished issue, one per model.
    models: int = 3
    # Real logs average 58 KB and runs 14 KB; shorter texts keep a year of
    # rows near 10 GB, with every row and index entry still there.
    log_bytes: int = 2000
    run_bytes: int = 300
    plan_bytes: int = 1000

    @property
    def finished(self) -> int:
        """The finished issues of the longer of the two windows."""
        return self.pull_requests_per_day * max(self.log_days, self.history_days)

    @property
    def unfinished(self) -> int:
        return round(self.pull_requests_per_day * self.unfinished_days)


# Weights of each kind of value, as one team's store and runs show them.
FINISHED_STATUSES = (("merged", 9), ("closed", 1))
UNFINISHED_STATUSES = (
    ("new", 1),
    ("planned", 2),
    ("implementing", 2),
    ("pr_open", 4),
    ("failed", 1),
)
TRIGGERS = (("resume", 205), ("pr_comments", 98), ("conflicts", 39), ("ci_failures", 22))
OUTCOMES = (("published", 6), ("updated", 2), ("error", 1), ("stalled", 1))
CHECKS = (("passing", 6), ("failing", 2), ("pending", 2))
REVIEWS = (("approved", 3), ("changes_requested", 2), ("none", 5))
MERGEABLE = (("clean", 7), ("conflict", 2), ("unknown", 1))
SIZES = (("S", 4), ("M", 3), ("L", 2), ("XL", 1))
VERBS = ("Add", "Fix", "Remove", "Rename", "Split", "Speed up", "Document", "Test")
NOUNS = ("cache", "login", "export", "billing", "search", "upload", "report")
# The word the title search looks for, in one title of `len(NOUNS)`.
SEARCHED = "billing"


def _pick(weights: Sequence[tuple[str, int]], index: int) -> str:
    """The value of `weights` for `index`: each comes its weight's share of
    every run of consecutive indexes as long as the weights' sum."""
    total = sum(weight for _, weight in weights)
    place = (index * 7919) % total
    for value, weight in weights:
        if place < weight:
            return value
        place -= weight
    raise AssertionError(index)


def _share(index: int, share: float) -> bool:
    """Whether `index` is one of the `share` of indexes, spread evenly."""
    return int((index + 1) * share) > int(index * share)


def _time(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


@dataclass
class _Rows:
    """The rows of one batch, by table."""

    issues: list[tuple[object, ...]]
    runs: list[tuple[object, ...]]
    pull_requests: list[tuple[object, ...]]
    history: list[tuple[object, ...]]


class _Builder:
    """Generates every row of a shape, in batches, oldest issue first."""

    def __init__(self, shape: Shape, now: datetime) -> None:
        self.shape = shape
        self.now = now
        weights = [1 / (rank + 1) for rank in range(shape.repositories)]
        total = sum(weights)
        self._cumulative = [part / total for part in accumulate(weights)]
        self._numbers = [0] * shape.repositories
        self._plan = encode_plan(
            "Change what the issue asks.\n\n## Approach\n\n"
            + "x" * shape.plan_bytes
            + "\n\n## Acceptance criteria\n\n- [ ] It does what the issue asks.\n"
        )
        self.counts: dict[str, int] = dict.fromkeys(
            ("issues", "waiting", "runs", "pull_requests", "history"), 0
        )

    def _repository(self, index: int) -> int:
        """A repository id from 1, the first ones busiest, as `1/rank`."""
        place = (index * 0.6180339887498949) % 1.0
        rank = min(bisect_right(self._cumulative, place), self.shape.repositories - 1)
        self._numbers[rank] += 1
        return rank + 1

    def batches(self) -> Iterator[_Rows]:
        rows = _Rows([], [], [], [])
        for index in range(self.shape.finished + self.shape.unfinished):
            self._add(rows, index)
            if len(rows.issues) + len(rows.history) >= _BATCH:
                yield rows
                rows = _Rows([], [], [], [])
        yield rows

    def _add(self, rows: _Rows, index: int) -> None:
        shape = self.shape
        repository = self._repository(index)
        number = self._numbers[repository - 1]
        finished = index < shape.finished
        if finished:
            age = (shape.finished - 1 - index) * _DAY / shape.pull_requests_per_day
            updated = self.now - timedelta(seconds=age)
            created = updated - timedelta(days=1, hours=index % 24)
            status = _pick(FINISHED_STATUSES, index)
        else:
            order = index - shape.finished
            age = order * shape.unfinished_days * _DAY / shape.unfinished
            updated = self.now - timedelta(seconds=age)
            created = updated - timedelta(hours=6 + order % 24)
            status = _pick(UNFINISHED_STATUSES, order)
        pull_request = self._pull_request(status, index, number)
        if finished and age < shape.history_days * _DAY:
            self._history(rows, index, repository, number, status, created, updated)
        if finished and age >= shape.log_days * _DAY:
            return
        waiting = not finished and _share(index - shape.finished, shape.waiting_share)
        identifier = self.counts["issues"] + 1
        log = self._log(index, number, status, updated, pull_request, waiting)
        rows.issues.append(
            (
                identifier,
                repository,
                number,
                json.dumps(log),
                self._plan,
                _time(created),
                _time(updated),
                _time(updated) if finished else None,
            )
        )
        self.counts["issues"] += 1
        self.counts["waiting"] += waiting
        self._runs(rows, identifier, index, created, updated)
        if pull_request is not None:
            rows.pull_requests.append(
                (
                    identifier,
                    pull_request,
                    _pick(CHECKS, index),
                    _time(updated),
                    _pick(REVIEWS, index),
                    _time(updated),
                    _pick(MERGEABLE, index),
                    _time(updated),
                    _time(updated),
                )
            )
            self.counts["pull_requests"] += 1

    def _pull_request(self, status: str, index: int, number: int) -> int | None:
        if status in ("merged", "pr_open"):
            return number + 100_000
        if status in ("new", "planned"):
            return None
        return number + 100_000 if _share(index, self.shape.pull_request_share) else None

    def _log(
        self,
        index: int,
        number: int,
        status: str,
        updated: datetime,
        pull_request: int | None,
        waiting: bool,
    ) -> dict[str, object]:
        slug_url = f"https://github.com/{self.shape.owner}/generated"
        log: dict[str, object] = {
            "version": LOG_VERSION,
            "issue": {
                "title": f"{VERBS[index % len(VERBS)]} the "
                f"{NOUNS[index % len(NOUNS)]} {number}",
                "url": f"{slug_url}/issues/{number}",
            },
            "status": status,
            "updated_at": _time(updated),
            "notes": "x" * self.shape.log_bytes,
        }
        if pull_request is not None:
            log["pull_request"] = {
                "number": pull_request,
                "url": f"{slug_url}/pull/{pull_request}",
            }
        if waiting:
            log["waiting"] = {
                "situation": "attention",
                "phase": "review",
                "next_step": "Answer the question on the issue.",
                "since": _time(updated),
            }
        return log

    def _runs(
        self,
        rows: _Rows,
        identifier: int,
        index: int,
        created: datetime,
        updated: datetime,
    ) -> None:
        count = 1 + index % (2 * self.shape.runs - 1)
        step = (updated - created) / count
        for run in range(1, count + 1):
            started = created + step * (run - 1)
            rows.runs.append(
                (
                    identifier,
                    run,
                    "plan" if run == 1 else _pick(TRIGGERS, index + run),
                    _time(started),
                    _time(started + step / 2),
                    _pick(OUTCOMES, index + run),
                    json.dumps({"rounds": [], "notes": "x" * self.shape.run_bytes}),
                )
            )
        self.counts["runs"] += count

    def _history(
        self,
        rows: _Rows,
        index: int,
        repository: int,
        number: int,
        status: str,
        created: datetime,
        updated: datetime,
    ) -> None:
        for model in range(self.shape.models):
            rows.history.append(
                (
                    repository,
                    number,
                    f"provider:model-{model}",
                    20_000 + index % 50_000,
                    status,
                    _pick(SIZES, index),
                    _pick(SIZES, index + 1),
                    "python",
                    1 + index % (2 * self.shape.runs - 1),
                    600 + index % 3600,
                    index % 4,
                    number + 100_000 if status == "merged" else None,
                    _time(created),
                    _time(created),
                    _time(created + (updated - created) / 2),
                    _time(updated),
                    _time(updated),
                )
            )
        self.counts["history"] += self.shape.models


_INSERT = {
    "issues": "INSERT INTO issues (id, repository_id, number, log, plan, "
    "created_at, updated_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
    "runs": "INSERT INTO runs (issue_id, run, trigger, started_at, finished_at, "
    "outcome, body) VALUES (?, ?, ?, ?, ?, ?, ?)",
    "pull_requests": "INSERT INTO pull_requests (issue_id, number, checks, "
    "checks_at, review, review_at, mergeable, mergeable_at, learned_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
    "history": history_rows.ADD,
}


def build(workspace: Path, shape: Shape, now: datetime) -> dict[str, int]:
    """Build the store of `shape` in `workspace`, as it is at `now`, and
    return how many rows of each kind it holds."""
    path = workspace / DATABASE
    if path.exists():
        raise ValueError(f"{path} exists; build into an empty folder.")
    workspace.mkdir(parents=True, exist_ok=True)
    store = SQLiteStore(path, GITHUB_COM)
    store.issues()  # Creates the database at the head revision.
    builder = _Builder(shape, now)
    with closing(sqlite3.connect(path, isolation_level=None)) as connection:
        connection.execute("PRAGMA synchronous = OFF")
        connection.execute("BEGIN")
        connection.executemany(
            "INSERT INTO repositories (id, host, owner, name) VALUES (?, ?, ?, ?)",
            [
                (rank + 1, GITHUB_COM.hostname, shape.owner, f"repository-{rank}")
                for rank in range(shape.repositories)
            ],
        )
        for rows in builder.batches():
            for table, statement in _INSERT.items():
                connection.executemany(statement, getattr(rows, table))
        connection.execute("COMMIT")
    store.optimize()
    (workspace / SHAPE_FILE).write_text(
        json.dumps({"shape": asdict(shape), "now": _time(now)}, indent=2) + "\n"
    )
    return builder.counts


# The statements run while a call is timed, which `_recording` collects.
_recorded: list[str] | None = None


@contextmanager
def _recording() -> Iterator[None]:
    """Trace every statement of the connections opened while it lasts."""
    connect = schema.connect

    def traced(path: Path) -> sqlite3.Connection:
        connection = connect(path)
        connection.set_trace_callback(_record)
        return connection

    schema.connect = traced
    try:
        yield
    finally:
        schema.connect = connect


def _record(statement: str) -> None:
    if _recorded is not None and statement.lstrip().upper().startswith(
        ("SELECT", "WITH", "INSERT", "UPDATE", "DELETE")
    ):
        _recorded.append(statement)


def _timed(
    call: Callable[[], object], calls: int, path: Path
) -> dict[str, object]:
    """The median and slowest of `calls` calls after one that warms up, and
    the plan of each statement they ran."""
    global _recorded
    call()
    _recorded = []
    seconds = []
    try:
        for _ in range(calls):
            started = time.perf_counter()
            call()
            seconds.append(time.perf_counter() - started)
        shapes: dict[str, list[str]] = {}
        for statement in _recorded:
            shapes.setdefault(_shape_of(statement), []).append(statement)
    finally:
        _recorded = None
    return {
        "median_ms": round(statistics.median(seconds) * 1000, 1),
        "max_ms": round(max(seconds) * 1000, 1),
        "calls": calls,
        "statements": [
            {
                "sql": shape,
                "per_call": round(len(examples) / calls, 1),
                **_planned(examples[0], path),
            }
            for shape, examples in shapes.items()
        ],
    }


def _shape_of(statement: str) -> str:
    """A statement with its values as `?`, so the reads of many rows by one
    query count as one, cut to its start."""
    shape = re.sub(r"\b\d+(?:\.\d+)?\b", "?", re.sub(r"'(?:[^']|'')*'", "?", statement))
    return shape if len(shape) <= 600 else shape[:600] + "…"


def _planned(statement: str, path: Path) -> dict[str, object]:
    """A statement's plan; `scans` lists the steps that read a whole table
    or index instead of searching it."""
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as connection:
        plan = [
            str(row[3])
            for row in connection.execute(f"EXPLAIN QUERY PLAN {statement}")
        ]
    return {
        "plan": plan,
        "scans": [step for step in plan if step.startswith("SCAN ")],
    }


def _sizes(path: Path) -> dict[str, int]:
    """Bytes of each table and index, largest first."""
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as connection:
        rows = connection.execute(
            "SELECT name, SUM(pgsize) FROM dbstat GROUP BY name ORDER BY 2 DESC"
        ).fetchall()
    return {str(name): int(size) for name, size in rows}


def _counts(path: Path) -> dict[str, int]:
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as connection:
        return {
            table: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608
            for table in ("repositories", "issues", "runs", "pull_requests", "history")
        }


def _routes(shape: Shape) -> list[str]:
    busiest = f"{shape.owner}/repository-0"
    quietest = f"{shape.owner}/repository-{shape.repositories - 1}"
    return [
        "/api/overview",
        "/api/sidebar",
        "/api/inbox",
        "/api/issues?limit=50",
        "/api/issues?status=failed&sort=-number&limit=50",
        "/api/issues?status=waiting&limit=50",
        f"/api/issues?status=all&q={SEARCHED}&sort=title&limit=50",
        f"/api/repositories/{busiest}?limit=50",
        f"/api/repositories/{quietest}?limit=50",
    ]


def measure(workspace: Path, calls: int) -> dict[str, Any]:
    """Time the reads and writes that grow with the store in `workspace`."""
    saved = json.loads((workspace / SHAPE_FILE).read_text())
    shape = Shape(**saved["shape"])
    path = workspace / DATABASE
    timings: dict[str, object] = {}
    with _recording():
        store = SQLiteStore(path, GITHUB_COM)
        client = TestClient(create_app(lambda: store), base_url="http://127.0.0.1:8642")
        for route in _routes(shape):

            def get(route: str = route) -> object:
                response = client.get(route)
                if response.status_code != 200:
                    raise RuntimeError(f"{route} answered {response.status_code}")
                return response.json()

            timings[route] = _timed(get, calls, path)
        slug = f"{shape.owner}/repository-0"
        numbers = iter(range(10_000_000, 20_000_000))

        def save_new() -> None:
            issue = IssueReference.from_slug(slug, next(numbers), GITHUB_COM)
            store.save_log(issue, _new_log())

        timings["save_log new issue"] = _timed(save_new, calls, path)
        existing = _existing(store, shape)
        found = store.log(existing)
        if found is None:
            raise ValueError(f"{existing.slug}#{existing.number} has no log.")
        log: dict[str, object] = found

        def save_existing() -> None:
            log["updated_at"] = _time(datetime.now(UTC))
            store.save_log(existing, log)

        timings["save_log existing issue"] = _timed(save_existing, calls, path)
        timings.update(_history_reads(store, shape, calls, path))
    return {
        "shape": asdict(shape),
        "built_at": saved["now"],
        "measured_at": _time(datetime.now(UTC)),
        "commit": _commit(),
        "rows": _counts(path),
        "database_bytes": path.stat().st_size,
        "sizes": _sizes(path),
        "timings": timings,
    }


def _keys(shape: Shape) -> list[HistoryKey]:
    """Every key the generated history holds: each size and model, in python."""
    return [
        HistoryKey(size, f"provider:model-{model}", "python")
        for size, _ in SIZES
        for model in range(shape.models)
    ]


def _history_reads(
    store: SQLiteStore, shape: Shape, calls: int, path: Path
) -> dict[str, object]:
    """The estimate's read of each key, then all of its figures at once."""
    busiest, quietest = (
        f"{shape.owner}/repository-{index}" for index in (0, shape.repositories - 1)
    )
    timings: dict[str, object] = {}
    for key in _keys(shape):
        name = f"{key.size} {key.model} {key.toolchain}"
        for slug in (busiest, quietest):
            timings[f"Store.project_history {slug} {name}"] = _timed(
                lambda slug=slug, key=key: store.project_history(slug, key, SAMPLE),
                calls,
                path,
            )
        timings[f"Store.owner_history {name}"] = _timed(
            lambda key=key: store.owner_history(shape.owner, key, SAMPLE), calls, path
        )

    def figures() -> None:
        history = History(store, busiest)
        for key in _keys(shape):
            history.tokens(key.size, key.model, key.toolchain)
            history.time(key.size, key.model, key.toolchain)

    timings[f"History figures {busiest}"] = _timed(figures, calls, path)
    return timings


def _new_log() -> dict[str, object]:
    return {
        "version": LOG_VERSION,
        "issue": {"title": "A new issue", "url": "https://github.com/new"},
        "status": "new",
        "updated_at": _time(datetime.now(UTC)),
    }


def _existing(store: SQLiteStore, shape: Shape) -> IssueReference:
    """The busiest repository's newest unfinished issue with several runs."""
    slug = f"{shape.owner}/repository-0"
    for listed, number in reversed(store.issues(slug)):
        issue = IssueReference.from_slug(listed, number, GITHUB_COM)
        log = store.log(issue)
        runs = log.get("runs", []) if log else []
        if isinstance(runs, list) and len(runs) > 1 and store.finished_at(issue) is None:
            return issue
    raise ValueError(f"{slug} has no unfinished issue with runs.")


def _commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],  # noqa: S607
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def write_report(report: dict[str, Any], folder: Path = REPORTS) -> Path:
    """Write `report` as `store-scale-<time>-<commit>.json` in `folder`."""
    folder.mkdir(parents=True, exist_ok=True)
    moment = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = folder / f"store-scale-{moment}-{report['commit']}.json"
    path.write_text(json.dumps(report, indent=2) + "\n")
    return path


def _summary(report: dict[str, Any]) -> list[str]:
    lines = [f"rows: {report['rows']}", f"database: {report['database_bytes']:,} bytes"]
    for name, timing in report["timings"].items():
        scans = sum(bool(each["scans"]) for each in timing["statements"])
        lines.append(
            f"{timing['median_ms']:>9.1f} ms median {timing['max_ms']:>9.1f} ms max"
            f"  {scans} scanning  {name}"
        )
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    building = commands.add_parser("build", help="build a generated store")
    building.add_argument("workspace", type=Path)
    defaults = Shape()
    for field in fields(Shape):
        if field.name in (
            "pull_requests_per_day",
            "log_days",
            "history_days",
            "repositories",
        ):
            building.add_argument(
                f"--{field.name.replace('_', '-')}",
                type=int,
                default=getattr(defaults, field.name),
            )
    measuring = commands.add_parser("measure", help="time a generated store")
    measuring.add_argument("workspace", type=Path)
    measuring.add_argument("--calls", type=int, default=5)
    args = parser.parse_args(argv)
    if args.command == "build":
        shape = Shape(
            pull_requests_per_day=args.pull_requests_per_day,
            log_days=args.log_days,
            history_days=args.history_days,
            repositories=args.repositories,
        )
        started = time.perf_counter()
        counts = build(args.workspace, shape, datetime.now(UTC))
        print(f"built {counts} in {time.perf_counter() - started:.0f} s")
        return 0
    report = measure(args.workspace, args.calls)
    print("\n".join(_summary(report)))
    print(write_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Fakes and small helpers shared by the tests."""

from __future__ import annotations

import io
import json
import os
import re
import signal
import sqlite3
import subprocess
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, closing, contextmanager
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any, cast

import httpx2
import openai
import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool

from wonka import cli, models, prompts, settings, toolchain
from wonka.apply.review import STANDING_CRITERIA
from wonka.git import IssueReference
from wonka.sandbox.podman import ISSUE_LABEL
from wonka.store import DATABASE, HistoryRow, Store, UsageRow
from wonka.store.history_rows import COLUMNS
from wonka.store.sqlite import SQLiteStore
from wonka.workspace.issue import IssueWorkspace

ISSUE_URL = "https://github.com/acme/widgets/issues/42"


BRANCH = "wonka/42-add-a-feature"


PULL_REQUEST_URL = "https://github.com/acme/widgets/pull/7"


SANDBOX_IMAGE = "localhost/wonka-python"
# The shipped images, for a folder that declares no version.
PYTHON_IMAGE = "ghcr.io/astral-sh/uv:debian"
GO_IMAGE = "docker.io/library/golang:1"
NODE_IMAGE = "docker.io/library/node:lts"
RUST_IMAGE = "docker.io/library/rust:1"
# The repository whose code the default toolchains run, as `resolve` sets it.
CODE_SLUG = "acme/widgets"
# Each toolchain's commands in its shipped image.
PYTHON_DEFAULTS = replace(toolchain.PYTHON_DEFAULTS, image=PYTHON_IMAGE, slug=CODE_SLUG)
GO_DEFAULTS = replace(toolchain.GO_DEFAULTS, image=GO_IMAGE, slug=CODE_SLUG)
NODE_DEFAULTS = replace(toolchain.NODE_DEFAULTS, image=NODE_IMAGE, slug=CODE_SLUG)
RUST_DEFAULTS = replace(toolchain.RUST_DEFAULTS, image=RUST_IMAGE, slug=CODE_SLUG)
# What pasta answers when it can keep an install to the proxy it is given.
PASTA_VERSION = "passt 2024_10_30.e6ffa5e"
PASTA_HELP = (
    "usage: pasta [OPTION]...\n"
    "  --no-map-gw\t\tDon't map the gateway address\n"
    "  --map-guest-addr ADDR\tMap ADDR as guest address\n"
    "  --tcp-ports SPEC\tForward TCP ports\n"
    "  --udp-ports SPEC\tForward UDP ports\n"
)


# Far above what a linear scan of a test's input takes, far below a quadratic one.
STUCK_SECONDS = 10


@contextmanager
def not_stuck() -> Iterator[None]:
    """Fail the test, instead of hanging the run, when the block does not end."""

    def stop(*_: object) -> None:
        raise AssertionError(f"still running after {STUCK_SECONDS} seconds")

    previous = signal.signal(signal.SIGALRM, stop)
    signal.alarm(STUCK_SECONDS)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def workspace_clone(tmp_path: Path) -> Path:
    """Create the clone of issue acme/widgets#7 in the configured workspace."""
    clone = tmp_path / "workspace" / "acme" / "widgets" / "7" / "repo"
    clone.mkdir(parents=True)
    return clone


_STEP = re.compile(r"\d\d:\d\d:\d\d (.*)")
# A line of a command's log off a terminal: its time, level, and the rest,
# which after the subject starts as one of these when it is a logged step.
_STAMPED = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d ([A-Z]+) (.*)")
_STAMPED_STEP = re.compile(
    r"(?:\S+/\S+ )?(?:Started|Round \d|Marked the issue as|Added \d|Deleted folder|"
    r"Opened issue|Received the command|Could not find status comment) .*"
)


Step = Callable[[dict[str, BaseTool]], str | AIMessage | None]


def config_file() -> Path:
    """Return the config file of the test, which starts with its `[paths]`."""
    return Path(os.environ["WONKA_CONFIG"])


def configure(text: str) -> None:
    """Add TOML tables to the config file of the test."""
    with config_file().open("a", encoding="utf-8") as file:
        file.write(f"\n{text}")


def write_profiles(text: str, name: str = "models") -> None:
    """Write TOML profile tables to a file of the test's profiles folder."""
    folder = config_file().parent / "profiles"
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.toml").write_text(text, encoding="utf-8")


def sandbox(image: str = SANDBOX_IMAGE) -> None:
    """Run this test's clones in a sandbox of the given image."""
    configure(f'[toolchains.python]\nimage = "{image}"\n')


def podman_exits(
    monkeypatch: pytest.MonkeyPatch, returncode: int, stderr: str = ""
) -> None:
    """Make every podman call return at once with this exit code."""
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda arguments, **kwargs: subprocess.CompletedProcess(
            arguments, returncode, "", stderr
        ),
    )


def podman_variables(arguments: list[str]) -> dict[str, str]:
    """Return every variable a podman call's container starts with."""
    pairs = [arguments[i + 1] for i, value in enumerate(arguments) if value == "--env"]
    return dict(pair.split("=", 1) for pair in pairs)


class FakeModel:
    """Chat model for plain calls and doctor's explicitly bound-tool probes."""

    def __init__(self) -> None:
        self.answers = {
            "pull_request.md": "feat: add the feature\n\nAdds the feature.",
            "reply.md": "1: changed\nRenamed it as asked.",
            # Without verdicts every comment is acted on.
            "triage.md": "",
            "amend.md": "none",
            "lessons.md": "none",
            # Without lessons a compilation leaves the file as it is.
            "compile_lessons.md": "",
            # Without a usable message every commit gets Wonka's own.
            "commit.md": "",
            # Without a report the round keeps the fixed sentence.
            "step_report.md": "",
        }
        self.calls: list[tuple[str, str]] = []
        self.probe_outcome: str | Exception = "tool_call"
        self.probe_requests: list[str] = []
        self.bound_tools: list[tuple[list[str], str | None]] = []

    def bind_tools(
        self, tools: list[BaseTool], tool_choice: str | None = None
    ) -> FakeModel:
        self.bound_tools.append(([item.name for item in tools], tool_choice))
        return self

    def invoke(self, messages: list[tuple[str, str]] | str) -> AIMessage:
        if isinstance(messages, str):
            self.probe_requests.append(messages)
            if isinstance(self.probe_outcome, Exception):
                raise self.probe_outcome
            if self.probe_outcome == "text_only":
                return AIMessage("I cannot call tools.")
            return AIMessage(
                "",
                tool_calls=[
                    {
                        "name": "doctor_probe",
                        "args": {},
                        "id": "probe",
                        "type": "tool_call",
                    }
                ],
            )
        (_, system), (_, request) = messages
        name = next(name for name in self.answers if prompts.load(name) == system)
        self.calls.append((name, request))
        return AIMessage(self.answers[name])


# What a plan needs for the planning step to keep it.
PLAN_SECTIONS = (
    "\n## Steps\n1. Add it.\n\n## Acceptance criteria\n- The feature works\n"
)


PLAN = f"# Plan\n{PLAN_SECTIONS}"


SMALLER_PLAN = f"# Smaller plan\n{PLAN_SECTIONS}"


SPLIT = (
    "## Split\n\n### Add the parser\nRepository: acme/widgets\nScope: Parse it.\n"
    "Acceptance criteria:\n- It parses.\nAgreements: None\n\n"
    "### Add the command\nRepository: acme/widgets\nScope: Print it.\n"
    "Acceptance criteria:\n- It prints.\nAgreements: None\nAfter: Add the parser\n"
)


SPLIT_PLAN = f"# Plan\n\nOne change.\n\n{SPLIT}"


PERSON_ONLY_PLAN = (
    "## Summary\nAdd the packages.\n\n## For a person\n- Run `uv add httpx`.\n"
)


ALREADY_DONE_PLAN = "## Already done\n- `merge.py` dedupes predictions.\n"


class FakeAgentRuns:
    """Stand-in for LangChain agents.

    Each agent run takes the next step from `script`: a function that receives
    the run's tools by name, may call them, and may return the final message,
    as text or as a message carrying its tool calls for the log.
    Runs beyond the script answer with `reply`.
    """

    def __init__(self) -> None:
        self.reply = f"# Generated plan\n{PLAN_SECTIONS}"
        self.error: Exception | None = None
        self.script: list[Callable[[dict[str, BaseTool]], str | AIMessage | None]] = []
        self.model = FakeModel()
        self.created: list[dict[str, Any]] = []
        self.requests: list[str] = []
        self.configs: list[Any] = []

    def create_agent(self, **kwargs: object) -> FakeAgentRuns:
        self.created.append(kwargs)
        return self

    def stream(
        self, request: dict[str, Any], config: object, stream_mode: str
    ) -> Iterator[dict[str, Any]]:
        assert stream_mode == "values"
        self.requests.append(request["messages"][0]["content"])
        self.configs.append(config)
        if self.error:
            raise self.error
        tools = {item.name: item for item in self.created[-1]["tools"]}
        step = self.script.pop(0) if self.script else None
        reply = (step(tools) if step else None) or self.reply
        if isinstance(reply, AIMessage):
            yield {"messages": [reply]}
            return
        yield {"messages": [AIMessage([{"type": "text", "text": reply}])]}

    @property
    def tool_names(self) -> list[str]:
        return [item.name for item in self.created[-1]["tools"]]

    def forget(self) -> None:
        """Drop what was recorded so far, such as the planning run."""
        self.created.clear()
        self.requests.clear()
        self.configs.clear()


def git(path: Path, *arguments: str) -> str:
    """Run git directly to prepare or inspect a test repository."""
    result = subprocess.run(
        ["git", *arguments], cwd=path, text=True, capture_output=True, check=True
    )
    return result.stdout.strip()


def commit_file(repository: Path, name: str, content: str) -> None:
    target = repository / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    git(repository, "add", "--all")
    git(repository, "commit", "--message", f"Add {name}")


def own_files(clone: Path) -> Callable[[str], str | None]:
    """Return a reader that approves every package the clone already has."""

    def read(path: str) -> str | None:
        file = clone / path
        return file.read_text(encoding="utf-8") if file.is_file() else None

    return read


def writes(
    name: str, content: str = "VALUE = 1\n", report: str = "Changed files."
) -> Step:
    def step(tools: dict[str, BaseTool]) -> str:
        tools["write_file"].invoke({"path": name, "content": content})
        return report

    return step


def verdict(
    met: bool = True,
    criterion: str = "The feature works",
    evidence: str = "tests cover it",
) -> Step:
    def step(tools: dict[str, BaseTool]) -> str:
        tools["record_criterion"].invoke(
            {"criterion": criterion, "met": met, "evidence": evidence}
        )
        for standing in STANDING_CRITERIA:
            tools["record_criterion"].invoke(
                {"criterion": standing, "met": True, "evidence": "none is broken"}
            )
        return "Reviewed."

    return step


def fenced(request: str, tag: str) -> str:
    """Return the text of the first `<tag>` section of a request."""
    start = request.index(f"<{tag}")
    body = request.index(">\n", start) + 2
    return request[body : request.index(f"\n</{tag}>", body)]


def failed(output: str) -> CompletedProcess[str]:
    return CompletedProcess([], 1, output, "")


def steps(output: str) -> list[str]:
    """Return the logged steps of a command's stdout, without their time."""
    return [
        match[1] for line in output.splitlines() if (match := _STEP.fullmatch(line))
    ]


def check_lines(output: str, name: str) -> list[str]:
    """The lines a checklist printed for the check `name`."""
    return [line for line in output.splitlines() if f"] {name}:" in line]


def printed(output: str) -> list[str]:
    """Return the lines of a command's stdout that are not logged steps."""
    return [line for line in output.splitlines() if not _STEP.fullmatch(line)]


def stamped(output: str) -> list[str]:
    """Return each line a command logged, as its level and the rest, without its
    time; a line without a header is returned as it is."""
    return [
        f"{match[1]} {match[2]}" if (match := _STAMPED.fullmatch(line)) else line
        for line in output.splitlines()
    ]


def messages(output: str) -> list[str]:
    """Return the messages a command printed off a terminal, each after the issue
    it names, without the logged steps."""
    return [
        match[2]
        for line in output.splitlines()
        if (match := _STAMPED.fullmatch(line)) and not _STAMPED_STEP.fullmatch(match[2])
    ]


def issue_at(folder: Path) -> IssueWorkspace:
    """The issue whose folder is `<workspace>/<owner>/<repository>/<number>`."""
    reference = IssueReference(
        folder.parent.parent.name,
        folder.parent.name,
        int(folder.name),
        settings.github_host(),
    )
    return IssueWorkspace.for_issue(
        folder.parents[2], folder.parents[2] / DATABASE, reference
    )


@dataclass(frozen=True)
class StoredPlan:
    """A planned issue's plan in the store, read and written as a file's text.

    `str()` gives the issue's URL, which `wonka apply` takes, and `parent` the
    issue's folder, which holds its clone.
    """

    parent: Path
    issue_url: str | None = None
    """The issue's URL; by default, on the configured host."""

    @property
    def workspace(self) -> IssueWorkspace:
        return issue_at(self.parent)

    @property
    def url(self) -> str:
        if self.issue_url is not None:
            return self.issue_url
        reference = self.workspace.issue
        return (
            f"{settings.github_host().web_url}/{reference.slug}/issues/"
            f"{reference.number}"
        )

    def __str__(self) -> str:
        return self.url

    def read_text(self, encoding: str = "utf-8") -> str:
        workspace = self.workspace
        plan = workspace.store.plan(workspace.issue)
        assert plan is not None, f"{self.url} has no plan"
        return plan

    def write_text(self, text: str, encoding: str = "utf-8") -> int:
        workspace = self.workspace
        workspace.store.save_plan(workspace.issue, text)
        return len(text)

    def exists(self) -> bool:
        workspace = self.workspace
        return workspace.store.plan(workspace.issue) is not None

    def held(self) -> bool:
        workspace = self.workspace
        return workspace.store.held(workspace.issue)

    def hold(self) -> AbstractContextManager[None]:
        """Hold the issue, as another process working on it would."""
        workspace = self.workspace
        return workspace.store.hold(workspace.issue)


def read_log(issue: StoredPlan | Path) -> Any:
    """The log of a planned issue, or of the issue whose folder is given."""
    workspace = issue_at(issue.parent if isinstance(issue, StoredPlan) else issue)
    return workspace.store.log(workspace.issue)


def code_steps(issue: StoredPlan | Path) -> list[tuple[int | None, Any]]:
    """The code steps of a planned issue, or of the issue whose folder is
    given, each with the number of the run it ran in."""
    workspace = issue_at(issue.parent if isinstance(issue, StoredPlan) else issue)
    return workspace.store.code_steps(workspace.issue)


def corrupt_log(folder: Path) -> None:
    """Save a log for the issue of `folder` whose `criteria` is no JSON, as
    no save could leave it, so reading it fails."""
    workspace = issue_at(folder)
    workspace.store.save_log(workspace.issue, {"status": "pr_open"})
    store = cast(SQLiteStore, workspace.store)
    with closing(sqlite3.connect(store.path)) as connection, connection:
        connection.execute(
            "UPDATE issues SET criteria = 'not json' WHERE number = ?",
            (workspace.issue.number,),
        )


def write_log(issue: StoredPlan | Path, log: Any) -> None:
    """Replace the log of a planned issue, or of the issue whose folder is given."""
    workspace = issue_at(issue.parent if isinstance(issue, StoredPlan) else issue)
    workspace.store.save_log(workspace.issue, log)


def assert_timed_in_order(*steps: Any) -> None:
    """Check each step records its start and finish, one step after another."""
    times = [
        time for step in steps for time in (step["started_at"], step["finished_at"])
    ]
    assert times == sorted(times), times


def publish_first(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    implement: Step | None = None,
    review: Step | None = None,
) -> None:
    agent_runs.script = [
        implement or writes("feature.py"),
        review or verdict(),
        lambda tools: "Clean.",
    ]
    assert cli.main(["apply", str(plan)]) == 0
    agent_runs.forget()


def subjects(origin: Path) -> list[str]:
    """Commit subjects of the issue's branch on the remote, newest first."""
    return git(origin, "log", "--format=%s", f"main..{BRANCH}").splitlines()


class Terminal(io.StringIO):
    """Output that claims to be a terminal, so a spinner draws into it."""

    def isatty(self) -> bool:
        return True


class FakePodman:
    """Stand-in for `subprocess.run` while `wonka.sandbox` asks about containers.

    `containers` is the JSON listing `podman ps` returns, `listing_fails`
    makes that call fail, and every call is recorded in `calls`. `images` are
    the names `podman images` lists, and a pull of one in `pull_fails` fails.
    Podman starting a container is no part of what this fake answers.
    """

    def __init__(self) -> None:
        self.containers: list[dict[str, object]] = []
        self.listing_fails = False
        self.images: list[str] = []
        self.pull_fails: set[str] = set()
        self.calls: list[list[str]] = []

    def run(self, arguments: list[str], **kwargs: object) -> CompletedProcess[str]:
        self.calls.append(arguments)
        if arguments[1:2] == ["images"]:
            listing = [{"Names": [name]} for name in self.images] + [{"Names": None}]
            return CompletedProcess(arguments, 0, json.dumps(listing), "")
        if arguments[1:2] == ["pull"] and arguments[-1] in self.pull_fails:
            return CompletedProcess(arguments, 125, "", "manifest unknown")
        if arguments[1:2] != ["ps"]:
            return CompletedProcess(arguments, 0, "", "")
        return CompletedProcess(
            arguments,
            1 if self.listing_fails else 0,
            json.dumps(self.containers),
            "",
        )

    @property
    def listings(self) -> list[list[str]]:
        """The `podman ps` calls the fake answered."""
        return [call for call in self.calls if call[1:2] == ["ps"]]

    @property
    def pulled(self) -> list[str]:
        """The images the fake was asked to pull."""
        return [call[-1] for call in self.calls if call[1:2] == ["pull"]]

    @property
    def removed(self) -> list[str]:
        """The ids of the containers the fake was asked to remove."""
        return [call[-1] for call in self.calls if call[1:2] == ["rm"]]


def container(
    identifier: str, issue: str | None = None, image: str = "other"
) -> dict[str, object]:
    """A `podman ps --format json` entry, labelled for `issue` when given one."""
    labels = {ISSUE_LABEL: issue} if issue else None
    return {"Id": identifier, "Image": image, "State": "exited", "Labels": labels}


def spent_error() -> openai.APIStatusError:
    """DeepSeek's refusal of a request for a spent balance."""
    request = httpx2.Request("POST", "https://api.deepseek.com/chat/completions")
    return openai.APIStatusError(
        "Insufficient Balance",
        response=httpx2.Response(402, request=request),
        body=None,
    )


def spent(tools: object) -> str:
    """Refuse as a model call does, naming the configured model that ran out."""
    error = spent_error()
    setattr(error, models._SPENT_MODEL, settings.model_settings()["implement"].label)
    raise error


def stored_history(store: Store, owner: str) -> list[HistoryRow]:
    """Every history row of the owner's repositories, by slug, number, and
    model, read straight from the store's database."""
    assert isinstance(store, SQLiteStore), store
    if not store.path.exists():
        return []
    with closing(sqlite3.connect(store.path)) as connection:
        rows = connection.execute(
            "SELECT repositories.name, "  # noqa: S608
            f"{', '.join(f'history.{column}' for column in COLUMNS)} FROM history "
            "JOIN repositories ON repositories.id = history.repository_id "
            "WHERE repositories.owner = ? "
            "ORDER BY repositories.name, history.number, history.model",
            (owner,),
        ).fetchall()
    found = []
    for name, *row in rows:
        values = dict(zip(COLUMNS, row, strict=True))
        toolchains = str(values.pop("toolchains"))
        found.append(
            HistoryRow(
                slug=f"{owner}/{name}",
                toolchains=tuple(toolchains.split(",")) if toolchains else (),
                **cast(dict[str, Any], values),
            )
        )
    return found


def spend(store: Store, slug: str, day: date, tokens: int, number: int = 99) -> None:
    """Record that issue `number` of `slug` used `tokens` on a UTC day."""
    row = UsageRow(f"{day.isoformat()}T12", "implement", "m", "", input=tokens)
    owner, name = slug.split("/")
    store.save_usage(IssueReference(owner, name, number), slug, [row])

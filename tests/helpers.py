"""Fakes and small helpers shared by the tests."""

from __future__ import annotations

import io
import json
import os
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool

from wonka import cli, prompts
from wonka.bot import IDENTITY
from wonka.git import Check, Comment, GitError, IssueReference, PullRequest, UserAccount
from wonka.implement.review import SECURITY_CRITERION

ISSUE_URL = "https://github.com/acme/widgets/issues/42"
BRANCH = "wonka/42-add-a-feature"
PULL_REQUEST_URL = "https://github.com/acme/widgets/pull/7"
Step = Callable[[dict[str, BaseTool]], str | None]


def config_file() -> Path:
    """Return the config file of the test, which starts with its `[paths]`."""
    return Path(os.environ["WONKA_CONFIG"])


def configure(text: str) -> None:
    """Add TOML tables to the config file of the test."""
    with config_file().open("a", encoding="utf-8") as file:
        file.write(f"\n{text}")


class FakeModel:
    """Chat model for calls made without tools; answers by system prompt."""

    def __init__(self) -> None:
        self.answers = {
            "pull_request.md": "feat: add the feature\n\nAdds the feature.",
            "reply.md": "Renamed it as asked.",
            # Without verdicts every comment is acted on.
            "triage.md": "",
            "lessons.md": "none",
            # Without a usable message every commit gets Wonka's own.
            "commit.md": "",
        }
        self.calls: list[tuple[str, str]] = []

    def invoke(self, messages: list[tuple[str, str]]) -> AIMessage:
        (_, system), (_, request) = messages
        name = next(name for name in self.answers if prompts.load(name) == system)
        self.calls.append((name, request))
        return AIMessage(self.answers[name])


class FakeAgentRuns:
    """Stand-in for LangChain agents.

    Each agent run takes the next step from `script`: a function that receives
    the run's tools by name, may call them, and may return the final message.
    Runs beyond the script answer with `reply`.
    """

    def __init__(self) -> None:
        self.reply = "# Generated plan\n"
        self.error: Exception | None = None
        self.script: list[Callable[[dict[str, BaseTool]], str | None]] = []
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


class FakeGitHub:
    def __init__(self) -> None:
        self.account = UserAccount(IDENTITY)
        self.pull_request: PullRequest | None = None
        self.comments: list[Comment] = []
        self.created: list[dict[str, Any]] = []
        self.replies: list[tuple[int, str]] = []
        self.check_runs: list[Check] = []
        self.logs: dict[int, str] = {}
        self.checked_commits: list[str] = []
        self.checks_error: GitError | None = None
        self.labelled: list[IssueReference] = []
        self.listed: list[tuple[str, str]] = []
        self.drafts: list[bool] = []
        self.pull_request_states: dict[int, str] = {}
        self.state_lookups: list[tuple[str, int]] = []

    def labelled_issues(self, slug: str, label: str) -> tuple[IssueReference, ...]:
        self.listed.append((slug, label))
        return tuple(self.labelled)

    def find_pull_request(self, slug: str, branch: str) -> PullRequest | None:
        return self.pull_request

    def create_pull_request(self, slug: str, **fields: object) -> PullRequest:
        self.created.append({"slug": slug, **fields})
        self.pull_request = PullRequest(
            7, PULL_REQUEST_URL, draft=bool(fields["draft"]), node_id="PR_7"
        )
        return self.pull_request

    def set_draft(self, slug: str, pull_request: PullRequest, draft: bool) -> None:
        assert pull_request.node_id == "PR_7"
        self.drafts.append(draft)
        assert self.pull_request is not None
        self.pull_request = replace(self.pull_request, draft=draft)

    def pull_request_state(self, slug: str, number: int) -> str:
        self.state_lookups.append((slug, number))
        return self.pull_request_states.get(number, "open")

    def pull_request_comments(self, slug: str, number: int) -> tuple[Comment, ...]:
        return tuple(self.comments)

    def add_comment(self, slug: str, number: int, body: str) -> None:
        self.replies.append((number, body))

    def checks(self, slug: str, commit: str) -> tuple[Check, ...]:
        self.checked_commits.append(commit)
        if self.checks_error:
            raise self.checks_error
        return tuple(self.check_runs)

    def check_log(self, slug: str, check: Check) -> str:
        if check.id not in self.logs:
            raise GitError("gh failed: HTTP 404: Not Found")
        return self.logs[check.id]

    def checks_ran_on(self, commit: str) -> None:
        """Say which commit the pull request's checks ran on."""
        assert self.pull_request is not None
        self.pull_request = replace(self.pull_request, head_commit=commit)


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
        tools["record_criterion"].invoke(
            {"criterion": SECURITY_CRITERION, "met": True, "evidence": "none is broken"}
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


def read_log(plan: Path) -> Any:
    return json.loads((plan.parent / "log.json").read_text(encoding="utf-8"))


def publish_first(plan: Path, agent_runs: FakeAgentRuns) -> None:
    agent_runs.script = [writes("feature.py"), verdict(), lambda tools: "Clean."]
    assert cli.main(["implement", str(plan)]) == 0
    agent_runs.forget()


def subjects(origin: Path) -> list[str]:
    """Commit subjects of the issue's branch on the remote, newest first."""
    return git(origin, "log", "--format=%s", f"main..{BRANCH}").splitlines()


class Terminal(io.StringIO):
    """Output that claims to be a terminal, so a spinner draws into it."""

    def isatty(self) -> bool:
        return True

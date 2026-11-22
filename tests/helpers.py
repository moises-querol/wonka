"""Fakes and small helpers shared by the tests."""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import httpx2
import openai
import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool

from wonka import cli, models, prompts, settings
from wonka.apply.review import SECURITY_CRITERION
from wonka.bot import IDENTITY
from wonka.git import (
    GITHUB_COM,
    Check,
    Comment,
    GitError,
    Issue,
    IssueReference,
    LabelledIssue,
    NotFoundError,
    PullRequest,
    PullRequestFile,
    ReviewThread,
    UserAccount,
)
from wonka.sandbox.podman import ISSUE_LABEL

ISSUE_URL = "https://github.com/acme/widgets/issues/42"
BRANCH = "wonka/42-add-a-feature"
PULL_REQUEST_URL = "https://github.com/acme/widgets/pull/7"
SANDBOX_IMAGE = "localhost/wonka-python"
_STEP = re.compile(r"\d\d:\d\d:\d\d (.*)")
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


class FakeModel:
    """Chat model for plain calls and doctor's explicitly bound-tool probes."""

    def __init__(self) -> None:
        self.answers = {
            "pull_request.md": "feat: add the feature\n\nAdds the feature.",
            "reply.md": "1: changed\nRenamed it as asked.",
            "read_check.md": "1: The plan asks for the feature in its own module.",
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


class FakeGH:
    """Stand-in for `process.run` and `process.attached` in setup tests.

    `auth_status` answers `gh auth status` (a failure means no login),
    `logins` records `gh auth login` calls, and `labels` records
    `gh label create` calls; a name in `existing_labels` makes one fail with
    GitHub's "already exists" message, and an `(label, repository)` pair in
    `errors` fails with that error's message. `gh repo list` names
    `repositories`.
    """

    def __init__(self) -> None:
        self.auth_status: Exception | None = None
        self.logins: list[list[str]] = []
        self.labels: list[list[str]] = []
        self.existing_labels: set[str] = set()
        self.calls: list[list[str]] = []
        self.errors: dict[tuple[str, ...], Exception] = {}
        self.repositories: list[str] = []

    def attached(self, arguments: list[str]) -> int:
        self.calls.append(arguments)
        if arguments[:3] == ["gh", "auth", "login"]:
            self.logins.append(arguments)
            return 0
        raise AssertionError(f"unexpected command: {arguments}")

    def run(self, arguments: list[str], **kwargs: object) -> str:
        self.calls.append(arguments)
        if arguments[:3] == ["gh", "auth", "status"]:
            if isinstance(self.auth_status, Exception):
                raise self.auth_status
            return "logged in"
        if arguments[:3] == ["gh", "label", "create"]:
            self.labels.append(arguments)
            name = arguments[3]
            slug = arguments[arguments.index("--repo") + 1]
            failure = self.errors.get((name, slug))
            if isinstance(failure, Exception):
                raise failure
            if name in self.existing_labels:
                raise GitError(f"gh failed: label already exists: {name}")
            return ""
        if arguments[:3] == ["gh", "repo", "list"]:
            return "\n".join(self.repositories)
        if arguments[:2] == ["gh", "api"]:
            # `GitHub.current_user` asks for the login behind the `gh` session.
            return '{"login": "octocat"}'
        if arguments[1:] == ["--version"]:
            # The doctor's local checks ask each tool for its version.
            return f"{arguments[0]} version 1.2.3\n"
        raise AssertionError(f"unexpected command: {arguments}")


class FakeGitHub:
    def __init__(self) -> None:
        self.account = UserAccount(IDENTITY)
        self.host = GITHUB_COM
        self.pull_request: PullRequest | None = None
        self.comments: list[Comment] = []
        self.created: list[dict[str, Any]] = []
        self.replies: list[tuple[int, str]] = []
        self.check_runs: list[Check] = []
        self.check_statuses: list[Check] = []
        self.logs: dict[int, str] = {}
        self.requested_logs: list[int] = []
        self.checked_commits: list[str] = []
        self.checks_error: GitError | None = None
        self.labelled: list[LabelledIssue] = []
        self.by_repository: dict[str, list[LabelledIssue]] = {}
        self.searched: list[tuple[str, str]] = []
        self.listing_errors: dict[str, Exception] = {}
        self.search_error: Exception | None = None
        self.listed: list[tuple[str, str]] = []
        self.blocking_issues: dict[int, list[IssueReference]] = {}
        self.blocking_error: GitError | None = None
        self.blocking_lookups: list[IssueReference] = []
        self.drafts: list[bool] = []
        self.merges: list[tuple[int, str, str]] = []
        self.merge_error: GitError | None = None
        self.review_summaries: list[Comment] = []
        self.pull_request_states: dict[int, str] = {}
        self.state_errors: dict[int, Exception] = {}
        self.state_lookups: list[tuple[str, int]] = []
        self.current_login = "octocat"
        self.diagnostic_issue = Issue(
            IssueReference.parse(ISSUE_URL),
            "Add a feature",
            "Please add the feature.",
            (),
        )
        self.open_pull_requests: list[PullRequest] = []
        self.pull_requests_by_repository: dict[str, list[PullRequest]] = {}
        self.repository_contents: dict[tuple[str, str, str], bytes] = {}
        # Bytes of code per language, as GitHub counts them.
        self.repository_languages: dict[str, int] = {}
        # Extra paths of the branch's tree, beyond `repository_contents`.
        self.tree_paths: list[str] = []
        self.read_failures: dict[str, Exception] = {}
        self.content_reads: list[tuple[str, str, str]] = []
        self.removed_labels: list[tuple[int, str]] = []
        self.closed: list[int] = []
        self.added_labels: list[tuple[int, str]] = []
        self.thread_replies: list[tuple[int, int, str]] = []
        self.on_issue: list[Comment] = []
        self.on_pull_request: list[Comment] = []
        self.posted: dict[int, tuple[int, str]] = {}
        self.edits: list[tuple[int, str]] = []
        self.threads: list[ReviewThread] = []
        self.resolved: list[str] = []
        self.write_failures: dict[str, GitError] = {}
        self.label_error: GitError | None = None
        self.pull_request_file_list: tuple[PullRequestFile, ...] = ()
        self.file_lookups: list[tuple[str, int]] = []
        self.file_error: Exception | None = None
        self.latest_commit_sha = "a" * 40
        self.latest_commit_error: GitError | None = None
        self.latest_commits: list[tuple[str, str]] = []
        self.checks_by_commit: dict[str, list[Check]] = {}
        self.statuses_by_commit: dict[str, list[Check]] = {}
        self.created_issues: list[dict[str, Any]] = []
        self.issues: dict[int, Issue] = {}
        self.issue_labels: dict[int, set[str]] = {}
        self.comments_on_number: dict[int, list[Comment]] = {}
        self.closed_issue_numbers: list[int] = []
        self.closed_labelled: list[LabelledIssue] = []
        self.pull_requests_by_commit: dict[str, list[PullRequest]] = {}
        self.reviews_posted: list[tuple[int, str, list[tuple[str, int, str]]]] = []
        self.review_comment_edits: list[tuple[int, str]] = []
        self.reactions: list[tuple[str, int, str]] = []

    def current_user(self) -> str:
        if "identity" in self.read_failures:
            raise self.read_failures["identity"]
        return self.current_login

    def issue_details(self, reference: IssueReference) -> Issue:
        if "issue" in self.read_failures:
            raise self.read_failures["issue"]
        issue = self.issues.get(reference.number, self.diagnostic_issue)
        labels = self.issue_labels.get(reference.number)
        return (
            replace(issue, labels=tuple(sorted(labels)))
            if labels is not None
            else issue
        )

    def issue_comments(self, reference: IssueReference) -> tuple[Comment, ...]:
        if "comments" in self.read_failures:
            raise self.read_failures["comments"]
        posted = (
            self.comments_on_number.get(reference.number, [])
            if reference.number in self.issues
            else []
        )
        requests = [*self.open_pull_requests]
        if self.pull_request is not None:
            requests.append(self.pull_request)
        if any(request.number == reference.number for request in requests):
            return (
                *(
                    comment
                    for comment in (*self.comments, *self.on_pull_request)
                    if comment.kind == "conversation"
                ),
                *posted,
            )
        return (*self.comments, *self.on_issue, *posted)

    def pull_requests(self, slug: str) -> tuple[PullRequest, ...]:
        if "pull_requests" in self.read_failures:
            raise self.read_failures["pull_requests"]
        return tuple(
            self.pull_requests_by_repository.get(slug, self.open_pull_requests)
        )

    def contents(self, slug: str, path: str, branch: str) -> bytes:
        self.content_reads.append((slug, path, branch))
        if "contents" in self.read_failures:
            raise self.read_failures["contents"]
        try:
            return self.repository_contents[(slug, path, branch)]
        except KeyError:
            raise NotFoundError(f"gh failed: HTTP 404: {path} not found") from None

    def languages(self, slug: str) -> dict[str, int]:
        if "languages" in self.read_failures:
            raise self.read_failures["languages"]
        return dict(self.repository_languages)

    def tree(self, slug: str, branch: str) -> tuple[str, ...]:
        if "tree" in self.read_failures:
            raise self.read_failures["tree"]
        files = [
            path
            for (owner, path, ref) in self.repository_contents
            if owner == slug and ref == branch
        ]
        return (*files, *self.tree_paths)

    def labelled_issues(
        self, slug: str, label: str, state: str = "open"
    ) -> tuple[LabelledIssue, ...]:
        self.listed.append((slug, label))
        if slug in self.listing_errors:
            raise self.listing_errors[slug]
        open_issues = self.by_repository.get(slug, self.labelled)
        if state == "closed":
            return tuple(self.closed_labelled)
        if state == "all":
            return (*open_issues, *self.closed_labelled)
        return tuple(open_issues)

    def organisation_issues(
        self, organisation: str, label: str
    ) -> tuple[LabelledIssue, ...]:
        self.searched.append((organisation, label))
        if self.search_error:
            raise self.search_error
        return tuple(self.labelled)

    def open_blocking_issues(
        self, reference: IssueReference
    ) -> tuple[IssueReference, ...]:
        self.blocking_lookups.append(reference)
        if self.blocking_error:
            raise self.blocking_error
        return tuple(self.blocking_issues.get(reference.number, []))

    def find_pull_request(self, slug: str, branch: str) -> PullRequest | None:
        found = self.pull_request
        return found if found and found.branch in ("", branch) else None

    def pull_requests_for_commit(self, slug: str, sha: str) -> tuple[PullRequest, ...]:
        return tuple(self.pull_requests_by_commit.get(sha, []))

    def create_issue(self, slug: str, title: str, body: str) -> IssueReference:
        number = max((*self.issues, 99)) + 1
        reference = IssueReference.from_slug(slug, number, self.host)
        self.created_issues.append(
            {"slug": slug, "title": title, "body": body, "reference": reference}
        )
        self.issues[number] = Issue(reference, title, body, (), ())
        self.labelled.append(LabelledIssue(reference, title=title))
        return reference

    def close_issue(self, slug: str, number: int) -> None:
        self.closed_issue_numbers.append(number)
        closing = [issue for issue in self.labelled if issue.reference.number == number]
        self.labelled = [
            issue for issue in self.labelled if issue.reference.number != number
        ]
        self.closed_labelled.extend(closing)

    def latest_commit(self, slug: str, branch: str) -> str:
        self.latest_commits.append((slug, branch))
        if self.latest_commit_error:
            raise self.latest_commit_error
        return self.latest_commit_sha

    def close_pull_request(self, slug: str, number: int) -> None:
        if "close" in self.write_failures:
            raise self.write_failures["close"]
        self.closed.append(number)

    def add_label(self, slug: str, number: int, label: str) -> None:
        if self.label_error:
            raise self.label_error
        self.added_labels.append((number, label))

    def remove_label(self, slug: str, number: int, label: str) -> None:
        if self.label_error:
            raise self.label_error
        self.removed_labels.append((number, label))

    def create_pull_request(self, slug: str, **fields: object) -> PullRequest:
        self.created.append({"slug": slug, **fields})
        # The first pull request is #7, as PULL_REQUEST_URL says; later ones count up.
        number = 6 + len(self.created)
        self.pull_request = PullRequest(
            number,
            PULL_REQUEST_URL.replace("/7", f"/{number}"),
            draft=bool(fields["draft"]),
            node_id=f"PR_{number}",
            title=str(fields["title"]),
            branch=str(fields["branch"]),
        )
        return self.pull_request

    def set_draft(self, slug: str, pull_request: PullRequest, draft: bool) -> None:
        assert pull_request.node_id == "PR_7"
        self.drafts.append(draft)
        assert self.pull_request is not None
        self.pull_request = replace(self.pull_request, draft=draft)

    def read_pull_request(self, slug: str, number: int) -> PullRequest:
        found = [item for item in self.open_pull_requests if item.number == number]
        if not found:
            raise GitError(f"gh failed: HTTP 404: pull request {number}")
        return found[0]

    def pull_request_state(self, slug: str, number: int) -> str:
        self.state_lookups.append((slug, number))
        if number in self.state_errors:
            raise self.state_errors[number]
        return self.pull_request_states.get(number, "open")

    def pull_request_files(self, slug: str, number: int) -> tuple[PullRequestFile, ...]:
        self.file_lookups.append((slug, number))
        if self.file_error:
            raise self.file_error
        return self.pull_request_file_list

    def pull_request_comments(self, slug: str, number: int) -> tuple[Comment, ...]:
        return (*self.comments, *self.on_pull_request)

    def reviews(self, slug: str, number: int) -> tuple[Comment, ...]:
        return tuple(self.review_summaries)

    def merge_pull_request(
        self, slug: str, number: int, title: str, head_commit: str
    ) -> None:
        # Every attempt is recorded, so a test sees a refused merge not retried.
        self.merges.append((number, title, head_commit))
        if self.merge_error:
            raise self.merge_error

    def add_comment(self, slug: str, number: int, body: str) -> int:
        if "comment" in self.write_failures:
            raise self.write_failures["comment"]
        self.replies.append((number, body))
        comment_id = 9000 + len(self.posted)
        self.posted[comment_id] = (number, body)
        self.comments_on_number.setdefault(number, []).append(
            Comment(comment_id, "conversation", "wonka[bot]", "NONE", body, "")
        )
        return comment_id

    def add_reaction(self, slug: str, comment: Comment, content: str = "+1") -> None:
        if "reaction" in self.write_failures:
            raise self.write_failures["reaction"]
        self.reactions.append((comment.kind, comment.id, content))

    def edit_comment(self, slug: str, comment_id: int, body: str) -> None:
        if "edit" in self.write_failures:
            raise self.write_failures["edit"]
        assert comment_id in self.posted
        self.edits.append((comment_id, body))

    def status(self) -> str:
        """The latest text of Wonka's status comment."""
        (comment_id,) = [
            identifier
            for identifier, (_, body) in self.posted.items()
            if "<!-- wonka:status -->" in body
        ]
        edits = [body for identifier, body in self.edits if identifier == comment_id]
        return edits[-1] if edits else self.posted[comment_id][1]

    def reply_in_thread(
        self, slug: str, number: int, comment_id: int, body: str
    ) -> None:
        if "thread_reply" in self.write_failures:
            raise self.write_failures["thread_reply"]
        self.thread_replies.append((number, comment_id, body))

    def add_review(
        self,
        slug: str,
        number: int,
        commit: str,
        comments: Sequence[tuple[str, int, str]],
    ) -> tuple[Comment, ...]:
        """Post the comments as the gh token's owner, as a user account does."""
        if "review" in self.write_failures:
            raise self.write_failures["review"]
        self.reviews_posted.append((number, commit, list(comments)))
        posted = tuple(
            Comment(
                5000 + len(self.on_pull_request) + index,
                "review_comment",
                self.current_login,
                "OWNER",
                body,
                "",
                path=path,
                line=line,
            )
            for index, (path, line, body) in enumerate(comments)
        )
        self.on_pull_request.extend(posted)
        return posted

    def edit_review_comment(self, slug: str, comment_id: int, body: str) -> None:
        self.review_comment_edits.append((comment_id, body))

    def review_threads(self, slug: str, number: int) -> tuple[ReviewThread, ...]:
        if "threads" in self.write_failures:
            raise self.write_failures["threads"]
        return tuple(self.threads)

    def resolve_thread(self, slug: str, thread: ReviewThread) -> None:
        if "resolve" in self.write_failures:
            raise self.write_failures["resolve"]
        self.resolved.append(thread.id)

    def checks(self, slug: str, commit: str) -> tuple[Check, ...]:
        self.checked_commits.append(commit)
        if self.checks_error:
            raise self.checks_error
        if "checks" in self.read_failures:
            raise self.read_failures["checks"]
        runs = self.checks_by_commit.get(commit, self.check_runs)
        statuses = self.statuses_by_commit.get(commit, self.check_statuses)
        return (*runs, *statuses)

    def check_log(self, slug: str, check: Check) -> str:
        self.requested_logs.append(check.id)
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


def notices(github: FakeGitHub) -> list[str]:
    """Return the comments Wonka posted that are not its status comment."""
    return [
        body
        for _, body in github.posted.values()
        if "<!-- wonka:status -->" not in body
    ]


def read_log(plan: Path) -> Any:
    return json.loads((plan.parent / "log.json").read_text(encoding="utf-8"))


def assert_timed_in_order(*steps: Any) -> None:
    """Check each step records its start and finish, one step after another."""
    times = [
        time for step in steps for time in (step["started_at"], step["finished_at"])
    ]
    assert times == sorted(times), times


def publish_first(
    plan: Path,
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
    makes that call fail, and every call is recorded in `calls`. Podman
    starting a container is no part of what this fake answers.
    """

    def __init__(self) -> None:
        self.containers: list[dict[str, object]] = []
        self.listing_fails = False
        self.calls: list[list[str]] = []

    def run(self, arguments: list[str], **kwargs: object) -> CompletedProcess[str]:
        self.calls.append(arguments)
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


class FakeGh:
    """Answer `gh api` calls from canned responses keyed by request path."""

    def __init__(self, responses: dict[str, str]) -> None:
        self.responses = responses
        self.calls: list[list[str]] = []
        self.environments: list[dict[str, str]] = []
        self.inputs: list[str | None] = []

    def __call__(
        self,
        arguments: list[str],
        *,
        timeout: int,
        environment: dict[str, str],
        stdin: str | None = None,
    ) -> str:
        self.calls.append(arguments)
        self.environments.append(environment)
        self.inputs.append(stdin)
        for path, response in self.responses.items():
            if path in arguments:
                return response
        raise AssertionError(f"Unexpected gh call: {arguments}")


def api_comment(identifier: int, body: str, **extra: object) -> dict[str, Any]:
    return {
        "id": identifier,
        "user": {"login": "maintainer"},
        "author_association": "OWNER",
        "body": body,
        "updated_at": "2026-10-14T10:00:00Z",
        **extra,
    }

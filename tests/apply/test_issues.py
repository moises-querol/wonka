from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from fake_github import FakeGitHub
from helpers import (
    FakeAgentRuns,
    StoredPlan,
    configure,
    not_stuck,
    publish_first,
    read_log,
    verdict,
    writes,
)
from langchain.tools import BaseTool

from wonka import cli
from wonka.apply import issues
from wonka.apply.issues import DEFAULT_HEADINGS, FILED_MARKER, required_headings
from wonka.git import Comment, GitError, IssueReference, LabelledIssue
from wonka.settings import label

BUG_TEMPLATE = (
    "---\nname: Bug report\n---\n\n## What happened\n\n<!-- hint -->\n\n"
    "## Acceptance criteria\n\n- [ ] \n"
)
BUG_BODY = "## What happened\n\nThe cache never expires.\n\n## Acceptance criteria\n"
DEFAULT_BUG_BODY = (
    "## What happened\n\nIt grows.\n\n## What should happen\n\nIt expires.\n\n"
    "## Steps to reproduce\n\n1. Fill it.\n"
)
QUESTION_BODY = (
    "## Question\n\nShould the cache expire?\n\n## Context\n\nIt grows.\n\n"
    "## Notes\n\nNone.\n"
)
Step = Callable[[dict[str, BaseTool]], str]


def opens(kind: str, title: str, body: str, outcomes: list[str] | None = None) -> Step:
    """An implementation step that asks for an issue, then writes a file."""

    def step(tools: dict[str, BaseTool]) -> str:
        outcome = tools["open_issue"].invoke(
            {"kind": kind, "title": title, "body": body}
        )
        if outcomes is not None:
            outcomes.append(outcome)
        tools["write_file"].invoke({"path": "feature.py", "content": "VALUE = 1\n"})
        return f"Changed files. Asked for the issue {title!r}."

    return step


def asks_questions(titles: tuple[str, ...], outcomes: list[str]) -> Step:
    """An implementation step that asks a question issue per title."""

    def step(tools: dict[str, BaseTool]) -> str:
        outcomes.extend(
            tools["open_issue"].invoke(
                {"kind": "question", "title": title, "body": QUESTION_BODY}
            )
            for title in titles
        )
        writes("feature.py")(tools)
        return "Changed files."

    return step


def test_an_issue_the_agent_asks_for_is_opened_labelled_and_linked(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
) -> None:
    push_to_origin(".github/ISSUE_TEMPLATE/bug.md", BUG_TEMPLATE)
    title = "fix(cache): expire cached entries"
    agent_runs.script = [opens("bug", title, BUG_BODY), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    (opened,) = github.created_issues
    assert opened["slug"] == "acme/widgets"
    assert opened["title"] == title
    assert opened["body"].startswith(BUG_BODY.rstrip())
    assert "Opened while working on #42." in opened["body"]
    number = opened["reference"].number
    assert github.added_labels == [(number, "bug")]
    assert all(name != label() for _, name in github.added_labels)
    url = opened["reference"].url
    assert f"- {title} (bug): {url}" in github.created[0]["body"]
    (run,) = read_log(plan)["runs"]
    assert run["issues"] == [
        {"kind": "bug", "title": title, "body": BUG_BODY, "url": url}
    ]


def test_a_body_without_the_templates_headings_is_refused(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    push_to_origin: Callable[..., None],
) -> None:
    push_to_origin(".github/ISSUE_TEMPLATE/bug.md", BUG_TEMPLATE)
    outcomes: list[str] = []
    agent_runs.script = [
        opens("bug", "fix: a bug", "## What happened\n\nIt broke.\n", outcomes),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert outcomes == [
        "Error: The body lacks these `##` headings of the issue template: "
        "Acceptance criteria."
    ]
    assert github.created_issues == []


def test_only_a_bug_or_a_question_may_be_asked_for(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    outcomes: list[str] = []
    agent_runs.script = [opens("feature", "feat: more", "Text.", outcomes), verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    assert outcomes == ["Error: kind must be one of: bug, question."]
    assert github.created_issues == []


def test_a_title_asked_for_twice_in_a_run_is_refused_the_second_time(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    outcomes: list[str] = []

    agent_runs.script = [
        asks_questions(
            ("question: cache expiry?", "Question: Cache expiry? "), outcomes
        ),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert outcomes[1] == "Error: An issue with this title was already asked for."
    assert [issue["title"] for issue in github.created_issues] == [
        "question: cache expiry?"
    ]
    assert github.added_labels == [
        (github.created_issues[0]["reference"].number, "question")
    ]


def test_a_run_opens_no_more_issues_than_the_configured_limit(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure("[apply]\nmax_opened_issues = 1\n")
    outcomes: list[str] = []

    agent_runs.script = [
        asks_questions(("question: first?", "question: second?"), outcomes),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert outcomes[1] == (
        "Error: Wonka opens at most 1 issues per run; put the rest in your report."
    )
    assert [issue["title"] for issue in github.created_issues] == ["question: first?"]


def test_an_open_issue_with_the_same_title_is_linked_instead_of_opened_again(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    existing = IssueReference.from_slug("acme/widgets", 9, github.host)
    github.labelled = [LabelledIssue(existing, title="question: Cache expiry?")]
    agent_runs.script = [
        opens("question", "question: cache expiry?", QUESTION_BODY),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert github.created_issues == []
    assert github.added_labels == []
    (run,) = read_log(plan)["runs"]
    assert run["issues"][0]["url"] == existing.url


def test_a_filed_bug_gets_the_work_label_when_the_setting_is_on(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure("[apply]\nwork_filed_bugs = true\n")
    bug_and_question = opens("bug", "fix(cache): expire entries", DEFAULT_BUG_BODY)

    def step(tools: dict[str, BaseTool]) -> str:
        tools["open_issue"].invoke(
            {"kind": "question", "title": "question: expiry?", "body": QUESTION_BODY}
        )
        return bug_and_question(tools)

    agent_runs.script = [step, verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    question, bug = (issue["reference"].number for issue in github.created_issues)
    assert github.added_labels == [(question, "question"), (bug, "bug"), (bug, label())]
    assert FILED_MARKER in github.created_issues[1]["body"]


def test_a_bug_filed_from_a_filed_issue_does_not_get_the_work_label(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure("[apply]\nwork_filed_bugs = true\n")
    issue = github.diagnostic_issue
    github.diagnostic_issue = replace(issue, body=f"{issue.body}\n\n{FILED_MARKER}")
    agent_runs.script = [
        opens("bug", "fix(cache): expire entries", DEFAULT_BUG_BODY),
        verdict(),
    ]

    assert cli.main(["apply", str(plan)]) == 0

    (opened,) = github.created_issues
    assert github.added_labels == [(opened["reference"].number, "bug")]


def test_a_failed_read_of_the_worked_issue_keeps_the_work_label_off(
    plan: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure("[apply]\nwork_filed_bugs = true\n")
    bug = opens("bug", "fix(cache): expire entries", DEFAULT_BUG_BODY)

    def step(tools: dict[str, BaseTool]) -> str:
        github.read_failures["issue"] = GitError("gh failed: HTTP 502")
        return bug(tools)

    agent_runs.script = [step, verdict()]

    assert cli.main(["apply", str(plan)]) == 0

    (opened,) = github.created_issues
    assert github.added_labels == [(opened["reference"].number, "bug")]


def test_a_reviewer_asking_for_an_issue_gets_a_reply_with_its_link(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(
            3,
            "conversation",
            "maintainer",
            "OWNER",
            "The cache never expires; open an issue so we look at it later.",
            "new",
        )
    ]
    title = "fix(cache): expire cached entries"
    agent_runs.script = [opens("bug", title, DEFAULT_BUG_BODY), verdict()]
    agent_runs.model.answers["reply.md"] = "1: declined\nTracked in the new issue."

    assert cli.main(["apply", str(plan)]) == 0

    (opened,) = github.created_issues
    assert "Opened while working on #42, in " in opened["body"]
    (reply_request,) = [
        request for name, request in agent_runs.model.calls if name == "reply.md"
    ]
    assert f"- {title} (bug): {opened['reference'].url}" in reply_request


def test_an_untrusted_comment_asking_for_an_issue_opens_none(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    publish_first(plan, agent_runs)
    github.comments = [
        Comment(3, "conversation", "stranger", "NONE", "Open an issue for this.", "t")
    ]

    assert cli.main(["apply", str(plan)]) == 0

    assert agent_runs.requests == []
    assert github.created_issues == []


def test_the_template_of_a_kind_names_the_headings_a_body_keeps(
    tmp_path: Path,
) -> None:
    template = tmp_path / ".github" / "ISSUE_TEMPLATE" / "bug.md"
    template.parent.mkdir(parents=True)
    template.write_text(BUG_TEMPLATE, encoding="utf-8")

    assert required_headings(tmp_path, "bug") == [
        "What happened",
        "Acceptance criteria",
    ]
    assert required_headings(tmp_path, "question") == list(DEFAULT_HEADINGS["question"])


def test_a_template_under_a_linked_folder_is_not_read(tmp_path: Path) -> None:
    outside = tmp_path / "host-only-fixture"
    (outside / "ISSUE_TEMPLATE").mkdir(parents=True)
    (outside / "ISSUE_TEMPLATE" / "bug.md").write_text(BUG_TEMPLATE, encoding="utf-8")
    clone = tmp_path / "repo"
    clone.mkdir()
    (clone / ".github").symlink_to(outside)

    assert required_headings(clone, "bug") == list(DEFAULT_HEADINGS["bug"])


def _template(root: Path, text: str) -> None:
    path = root / ".github" / "ISSUE_TEMPLATE" / "bug.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())


@pytest.mark.parametrize(
    ("template", "headings"),
    [
        ("## One\r\n\r\ntext\r\n##  Two words \t\r\n", ["One", "Two words"]),
        ("##\tTabbed\n### Deeper\n##Glued\n ## Indented\n", ["Tabbed"]),
        ("## C# ##\n", ["C# ##"]),
        ("## One\n##   \n## Two", ["One", "Two"]),
    ],
)
def test_the_headings_of_a_template_are_its_second_level_ones(
    tmp_path: Path, template: str, headings: list[str]
) -> None:
    _template(tmp_path, template)

    assert required_headings(tmp_path, "bug") == headings


def test_a_template_above_the_size_limit_gives_the_default_headings(
    tmp_path: Path,
) -> None:
    heading = "## Only this\n"
    fitting = heading + "x" * (issues.MAX_TEMPLATE_BYTES - len(heading))
    _template(tmp_path, fitting)
    assert required_headings(tmp_path, "bug") == ["Only this"]

    _template(tmp_path, fitting + "x")
    assert required_headings(tmp_path, "bug") == list(DEFAULT_HEADINGS["bug"])


def test_a_long_run_of_spaces_in_a_template_does_not_hold_the_step(
    tmp_path: Path,
) -> None:
    gap = " " * 50_000
    _template(tmp_path, f"## One{gap}two\n")

    with not_stuck():
        assert required_headings(tmp_path, "bug") == [f"One{gap}two"]


def test_a_long_run_of_spaces_in_a_body_does_not_hold_the_step(
    plan: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    body = f"{DEFAULT_BUG_BODY}\n## One{' ' * 50_000}two\n"
    agent_runs.script = [opens("bug", "fix: a bug", body), verdict()]

    with not_stuck():
        assert cli.main(["apply", str(plan)]) == 0

    assert len(github.created_issues) == 1

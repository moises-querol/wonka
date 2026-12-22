from __future__ import annotations

from pathlib import Path

import pytest
from fake_github import FakeGitHub, notices
from helpers import SPLIT_PLAN, FakeAgentRuns, messages, read_log
from split_fixtures import write_log

from wonka import cli
from wonka.git import Comment, GitError, IssueReference, LabelledIssue
from wonka.settings import workspace_root
from wonka.work import command as work_command
from wonka.workspace.issue import IssueWorkspace

ISSUE = IssueReference("acme", "widgets", 42)
PARSER = IssueReference("acme", "widgets", 100)
COMMAND = IssueReference("acme", "widgets", 101)


def _split(agent_runs: FakeAgentRuns) -> int:
    """Plan issue 42 as a split into the parser and the command, after it."""
    agent_runs.script = [lambda tools: SPLIT_PLAN]
    return cli.main(["work", "acme/widgets"])


def test_a_split_plan_files_each_piece_as_an_unlabelled_sub_issue(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    assert _split(agent_runs) == 0

    parser, command = github.created_issues
    assert [parser["title"], command["title"]] == ["Add the parser", "Add the command"]
    assert parser["slug"] == command["slug"] == "acme/widgets"
    assert parser["body"] == (
        "Repository: acme/widgets\nScope: Parse it.\nAcceptance criteria:\n"
        "- It parses.\nAgreements: None\n\nPart of acme/widgets#42"
    )
    assert command["body"].endswith("After: Add the parser\n\nPart of acme/widgets#42")
    assert [number for number, _ in github.added_labels] == []
    assert github.sub_issue_links == {42: [100, 101]}
    assert github.blocked_by_links == {101: [100]}
    plan = labelled.read_text(encoding="utf-8")
    assert "### Add the parser (acme/widgets#100)\n" in plan
    assert "### Add the command (acme/widgets#101)\n" in plan
    assert read_log(labelled)["runs"] == []
    status = github.status()
    assert "### Wonka: Split into sub-issues" in status
    assert f"| {PARSER.url} Add the parser | acme/widgets | open | none yet |" in status
    assert notices(github) == []


def test_the_store_records_each_filed_piece_under_its_parent(
    labelled: Path, agent_runs: FakeAgentRuns
) -> None:
    assert _split(agent_runs) == 0
    store = IssueWorkspace.for_issue(workspace_root(), ISSUE).store
    store.save_log(PARSER, {"status": "merged"})

    store.forget(ISSUE)

    assert store.log(PARSER) is None


def test_an_interrupted_filing_files_only_the_pieces_not_filed_yet(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    create = github.create_issue

    def once(slug: str, title: str, body: str) -> IssueReference:
        if github.created_issues:
            raise GitError("gh failed: HTTP 502")
        return create(slug, title, body)

    with monkeypatch.context() as patched:
        patched.setattr(github, "create_issue", once)
        assert _split(agent_runs) == 1

    plan = labelled.read_text(encoding="utf-8")
    assert "### Add the parser (acme/widgets#100)\n" in plan
    assert "### Add the command\n" in plan
    assert github.sub_issue_links == {}
    # The piece filed is one of the split's already, as deliveries find it.
    store = IssueWorkspace.for_issue(workspace_root(), ISSUE).store
    assert store.parent(PARSER) == ISSUE
    link = github.add_sub_issue

    def fail_on_command(parent: IssueReference, sub_issue_id: int) -> None:
        if sub_issue_id == github.issue_id(COMMAND):
            raise GitError("gh failed: HTTP 502")
        link(parent, sub_issue_id)

    with monkeypatch.context() as patched:
        patched.setattr(github, "add_sub_issue", fail_on_command)
        assert cli.main(["work", "acme/widgets"]) == 1

    assert [issue["title"] for issue in github.created_issues] == [
        "Add the parser",
        "Add the command",
    ]
    assert github.sub_issue_links == {42: [100]}
    assert github.blocked_by_links == {101: [100]}

    # The blocked-by link already there is not added again; the parser, a
    # sub-issue since the last call, is planned.
    agent_runs.script = [lambda tools: "## Refused\nNot now.\n"]
    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(github.created_issues) == 2
    assert github.sub_issue_links == {42: [100, 101]}
    assert github.blocked_by_links == {101: [100]}
    assert len(agent_runs.requests) == 2


def test_the_sub_issues_are_worked_on_once_their_blockers_close(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _split(agent_runs)
    capsys.readouterr()
    agent_runs.script = [lambda tools: "## Refused\nNot now.\n"]

    assert cli.main(["work", "acme/widgets"]) == 0

    # The parser is planned as a labelled issue would be; the command waits.
    assert len(agent_runs.requests) == 2
    parser = IssueWorkspace.for_issue(workspace_root(), PARSER)
    assert parser.store.plan(PARSER) == "## Refused\nNot now.\n"
    log = parser.read_log()
    assert log is not None
    assert log["repository"] == "acme/widgets"
    output = messages(capsys.readouterr().out)
    assert f"{COMMAND.slug}#{COMMAND.number} Issue is blocked by: #100" in output
    assert IssueWorkspace.for_issue(workspace_root(), COMMAND).read_log() is None


def test_taking_the_label_off_the_parent_stops_its_sub_issues(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _split(agent_runs)
    github.issue_labels[42] = set()
    capsys.readouterr()

    assert work_command.step(github, PARSER) is False  # type: ignore[arg-type]

    assert "Skipped: the issue has no 'wonka' label." in capsys.readouterr().out
    assert len(agent_runs.requests) == 1


def test_the_parent_lists_its_sub_issues_and_closes_once_all_are_closed(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _split(agent_runs)
    pull_request = {"number": 7, "url": "https://github.com/acme/widgets/pull/7"}
    write_log(PARSER, "acme/widgets", pull_request=pull_request)
    github.closed_issue_numbers.append(100)

    work_command.step(github, ISSUE)  # type: ignore[arg-type]

    status = github.status()
    assert (
        f"| {PARSER.url} Add the parser | acme/widgets | closed | "
        "https://github.com/acme/widgets/pull/7 |"
    ) in status
    assert f"| {COMMAND.url} Add the command | acme/widgets | open |" in status
    assert 42 not in github.closed_issue_numbers
    github.closed_issue_numbers.append(101)

    work_command.step(github, ISSUE)  # type: ignore[arg-type]

    assert 42 in github.closed_issue_numbers
    assert "### Wonka: Done: every sub-issue is closed" in github.status()


def test_planning_a_parent_again_is_refused_once_a_piece_is_filed(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _split(agent_runs)
    plan = labelled.read_text(encoding="utf-8")
    github.on_issue = [
        Comment(301, "conversation", "maintainer", "OWNER", "/wonka plan One.", "t")
    ]

    work_command.step(github, ISSUE)  # type: ignore[arg-type]

    assert labelled.read_text(encoding="utf-8") == plan
    assert len(agent_runs.requests) == 1
    log = read_log(labelled)
    assert [(entry["id"], entry["outcome"]) for entry in log["commands"]] == [
        (301, "refused")
    ]
    (reply,) = [body for body in notices(github) if "filed as sub-issues" in body]
    assert "- acme/widgets#100: Add the parser" in reply
    assert "- acme/widgets#101: Add the command" in reply


def test_linking_a_split_looks_each_issue_up_once_and_lists_its_sub_issues_thrice(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    after_both = (
        "### Document it\nRepository: acme/widgets\nScope: Write it.\n"
        "Acceptance criteria:\n- It reads.\nAgreements: None\n"
        "After: Add the parser, Add the command\n"
    )
    agent_runs.script = [lambda tools: f"{SPLIT_PLAN}\n{after_both}"]

    assert cli.main(["work", "acme/widgets"]) == 0

    docs = IssueReference("acme", "widgets", 102)
    assert github.blocked_by_links == {101: [100], 102: [100, 101]}
    assert github.issue_id_lookups == [PARSER, COMMAND, docs]
    # Once to see whether a person split it, once to see what is linked, and
    # again once the pieces are.
    assert github.sub_issue_listings == [ISSUE, ISSUE, ISSUE]
    github.sub_issue_listings.clear()

    work_command.step(github, ISSUE)  # type: ignore[arg-type]

    # Once to see whether a person split it, and once for the status.
    assert github.sub_issue_listings == [ISSUE, ISSUE]
    assert f"| {docs.url} Document it | acme/widgets | open |" in github.status()


HAND_MADE = IssueReference("acme", "widgets", 7)


@pytest.mark.parametrize("closed", [False, True])
def test_a_parent_with_a_labelled_sub_issue_a_person_made_is_a_tracker(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
    closed: bool,
) -> None:
    github.sub_issue_links[42] = [7]
    github.issue_labels[7] = {"wonka"}
    if closed:
        github.closed_issue_numbers.append(7)

    assert cli.main(["work", "acme/widgets"]) == 0

    assert agent_runs.requests == []
    assert not labelled.exists()
    assert (
        f"acme/widgets#42 Skipped: {ISSUE.url} tracks labelled sub-issues "
        f"{HAND_MADE.url}; "
        "Wonka works those instead."
    ) in messages(capsys.readouterr().out)


def test_an_unlabelled_sub_issue_a_person_made_leaves_the_parent_worked(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.sub_issue_links[42] = [7]
    agent_runs.script = [lambda tools: "## Refused\nNot now.\n"]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert labelled.read_text(encoding="utf-8") == "## Refused\nNot now.\n"


def test_a_labelled_sub_issue_wonka_filed_leaves_the_parent_worked(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _split(agent_runs)
    github.issue_labels[100] = {"wonka"}
    github.closed_issue_numbers.extend([100, 101])

    work_command.step(github, ISSUE)  # type: ignore[arg-type]

    assert 42 in github.closed_issue_numbers
    assert "### Wonka: Done: every sub-issue is closed" in github.status()


def test_a_parent_whose_sub_issues_github_cannot_list_is_worked(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    github.read_failures["sub_issues"] = GitError("gh failed: HTTP 502")
    agent_runs.script = [lambda tools: "## Refused\nNot now.\n"]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert labelled.read_text(encoding="utf-8") == "## Refused\nNot now.\n"


def test_a_labelled_sub_issue_wonka_filed_follows_only_its_parents_label(
    labelled: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _split(agent_runs)
    github.issue_labels[42] = set()
    github.issue_labels[100] = {"wonka"}
    capsys.readouterr()

    assert work_command.step(github, PARSER) is False  # type: ignore[arg-type]

    assert "Skipped: the issue has no 'wonka' label." in capsys.readouterr().out
    assert len(agent_runs.requests) == 1


def test_a_labelled_sub_issue_wonka_filed_is_worked_once(
    labelled: Path, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _split(agent_runs)
    github.issue_labels[100] = {"wonka"}
    github.labelled.append(LabelledIssue(PARSER))
    agent_runs.script = [lambda tools: "## Refused\nNot now.\n"]

    assert cli.main(["work", "acme/widgets"]) == 0

    # The parent's split, then the parser once, though it is listed twice.
    assert len(agent_runs.requests) == 2

from __future__ import annotations

import re
from pathlib import Path
from subprocess import CompletedProcess

import pytest
from fake_github import FakeGitHub
from helpers import PLAN, FakeAgentRuns, configure, git, read_log, verdict, writes
from langchain_core.tools import BaseTool

from wonka import cli
from wonka.git import (
    GITHUB_COM,
    Issue,
    IssueReference,
    LabelledIssue,
    PullRequest,
    RepositoryReference,
)
from wonka.plan import command as plan_command
from wonka.serve.events import Router
from wonka.store import open_store
from wonka.targets import (
    branch_issue,
    branch_stem,
    candidate_repositories,
    changes,
    new_issue_log,
)
from wonka.work import command as work_command
from wonka.work import in_review
from wonka.workspace.issue import IssueWorkspace
from wonka.workspace.log import new_log

TRACKER_ISSUE = IssueReference("acme", "tracker", 5)


def _issue(*labels: str, reference: IssueReference = TRACKER_ISSUE) -> Issue:
    return Issue(reference, "Add a feature", "Please add it.", (), labels)


def test_without_code_repositories_an_issue_changes_its_own_repository() -> None:
    assert candidate_repositories(_issue("wonka:acme/widgets")) == ("acme/tracker",)
    log = new_issue_log(_issue("wonka:acme/widgets"))
    assert log["repository"] == "acme/tracker"
    assert "candidates" not in log


@pytest.mark.parametrize(
    ("listed", "labels", "candidates"),
    [
        # The label names one of the listed repositories.
        (
            ["acme/widgets", "acme/gadgets"],
            ["wonka", "wonka:acme/gadgets"],
            ("acme/gadgets",),
        ),
        # Several labels name several of them.
        (
            ["acme/widgets", "acme/gadgets", "acme/tracker"],
            ["wonka:acme/widgets", "wonka:acme/gadgets"],
            ("acme/gadgets", "acme/widgets"),
        ),
        # Without a label, the only repository listed.
        (["acme/widgets"], ["wonka"], ("acme/widgets",)),
        # Without a label, every repository listed.
        (
            ["acme/widgets", "acme/tracker"],
            ["wonka"],
            ("acme/widgets", "acme/tracker"),
        ),
    ],
)
def test_the_repositories_to_change_come_from_the_labels_or_the_list(
    listed: list[str], labels: list[str], candidates: tuple[str, ...]
) -> None:
    configure(f"[github]\ncode_repositories = {listed!r}\n".replace("'", '"'))

    assert candidate_repositories(_issue(*labels)) == candidates
    log = new_issue_log(_issue(*labels))
    assert log["repository"] == candidates[0]
    assert log.get("candidates", list(candidates)) == list(candidates)


def test_an_issue_that_names_an_unlisted_repository_is_refused() -> None:
    configure('[github]\ncode_repositories = ["acme/widgets", "acme/gadgets"]\n')

    with pytest.raises(ValueError, match=r"names other/repo to change, which \[github"):
        candidate_repositories(_issue("wonka:acme/widgets", "wonka:other/repo"))


def test_the_target_label_follows_the_configured_label() -> None:
    configure(
        '[github]\nlabel = "bot"\n'
        'code_repositories = ["acme/widgets", "acme/gadgets"]\n'
    )

    assert candidate_repositories(_issue("bot:acme/gadgets")) == ("acme/gadgets",)
    assert candidate_repositories(_issue("wonka:acme/gadgets")) == (
        "acme/widgets",
        "acme/gadgets",
    )


def test_a_branch_in_another_repository_names_the_issue_s_repository() -> None:
    assert branch_stem("wonka/", TRACKER_ISSUE, "acme/tracker") == "wonka/5-"
    assert branch_stem("wonka/", TRACKER_ISSUE, "acme/widgets") == (
        "wonka/acme/tracker/5-"
    )


@pytest.mark.parametrize(
    ("branch", "issue"),
    [
        ("wonka/42-add-it", IssueReference("acme", "widgets", 42)),
        ("wonka/acme/tracker/5-add-it", TRACKER_ISSUE),
        ("feature/42-add-it", None),
        ("wonka/add-it", None),
        ("wonka/../x/5-add-it", None),
    ],
)
def test_a_branch_leads_back_to_its_issue(
    branch: str, issue: IssueReference | None
) -> None:
    assert branch_issue("wonka/", branch, "acme/widgets", GITHUB_COM) == issue


def test_only_an_issue_whose_log_says_so_changes_another_repository(
    tmp_path: Path,
) -> None:
    widgets_issue = IssueReference("acme", "widgets", 42)
    assert changes(widgets_issue, "acme/widgets")
    assert not changes(TRACKER_ISSUE, "acme/widgets")

    workspace = IssueWorkspace.for_issue(tmp_path / "workspace", TRACKER_ISSUE)
    workspace.root.mkdir(parents=True)
    workspace.write_log(
        new_log("acme/widgets", {"url": TRACKER_ISSUE.url, "number": 5, "title": "x"})
    )

    assert changes(TRACKER_ISSUE, "acme/widgets")
    assert not changes(TRACKER_ISSUE, "acme/tracker")


@pytest.fixture
def cloned(origin: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Clone every repository from the local remote; return the slugs cloned."""
    slugs: list[str] = []

    def clone_url(self: RepositoryReference) -> str:
        slugs.append(self.slug)
        return str(origin)

    monkeypatch.setattr(RepositoryReference, "clone_url", property(clone_url))
    return slugs


@pytest.fixture
def tracker_issue(
    github: FakeGitHub,
    agent_runs: FakeAgentRuns,
    suite_results: list[CompletedProcess[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> Issue:
    """An issue of acme/tracker, labelled to change acme/widgets."""
    configure(
        "[github]\n"
        'repositories = ["acme/tracker"]\n'
        'code_repositories = ["acme/widgets", "acme/gadgets"]\n'
    )
    issue = _issue("wonka", "wonka:acme/widgets")
    github.diagnostic_issue = issue
    github.labelled = [LabelledIssue(TRACKER_ISSUE)]

    class PlanGitHub:
        def __init__(self, account: object) -> None:
            self.account = account

        def issue(self, reference: IssueReference) -> Issue:
            return github.diagnostic_issue

        def languages(self, slug: str) -> dict[str, int]:
            return {}

    monkeypatch.setattr(plan_command, "GitHub", PlanGitHub)
    return issue


def test_work_implements_a_tracker_issue_in_the_repository_it_names(
    tracker_issue: Issue,
    cloned: list[str],
    origin: Path,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
) -> None:
    agent_runs.script = [
        lambda tools: PLAN,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work"]) == 0

    workspace = tmp_path / "workspace"
    log = read_log(workspace / "acme" / "tracker" / "5")
    assert log["repository"] == "acme/widgets"
    assert log["branch"] == "wonka/acme/tracker/5-add-a-feature"
    assert set(cloned) == {"acme/widgets"}
    assert "implemented in the repository acme/widgets" in agent_runs.requests[0]
    assert git(origin, "branch", "--list", "wonka/*") == (
        "wonka/acme/tracker/5-add-a-feature"
    )
    (created,) = github.created
    assert created["slug"] == "acme/widgets"
    assert str(created["title"]).endswith("(acme/tracker#5)")
    assert "Closes acme/tracker#5" in str(created["body"])
    # The tests that passed before any change are remembered for the
    # repository changed, beside its own issues.
    store = open_store(workspace)
    assert store.baseline("acme/widgets") is not None
    assert store.baseline("acme/tracker") is None
    # The status comment stays on the issue.
    assert "<!-- wonka:status -->" in github.status()


def test_a_later_label_does_not_move_the_repository(
    tracker_issue: Issue,
    cloned: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
) -> None:
    agent_runs.script = [lambda tools: PLAN]
    cli.main(["plan", TRACKER_ISSUE.url])
    github.diagnostic_issue = _issue("wonka", "wonka:acme/gadgets")

    cli.main(["plan", TRACKER_ISSUE.url])

    log = read_log(tmp_path / "workspace" / "acme" / "tracker" / "5")
    assert log["repository"] == "acme/widgets"
    assert set(cloned) == {"acme/widgets"}


def _read_every_clone(tools: dict[str, BaseTool]) -> str:
    """Plan acme/gadgets after listing and reading through the planning tools."""
    listing = tools["list_files"].invoke({"path": "."})
    assert listing.splitlines() == [
        "acme/gadgets/app.py",
        "acme/gadgets/uv.lock",
        "acme/widgets/app.py",
        "acme/widgets/uv.lock",
    ]
    assert tools["read_file"].invoke({"path": "acme/gadgets/app.py"}) == "answer = 42\n"
    assert "acme/widgets/app.py:1:" in tools["search_files"].invoke(
        {"pattern": "answer"}
    )
    return "## Repository\n`acme/gadgets`\n\n" + PLAN


def test_an_issue_with_several_labels_is_planned_and_changes_the_one_named(
    tracker_issue: Issue,
    cloned: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
) -> None:
    github.diagnostic_issue = _issue(
        "wonka", "wonka:acme/widgets", "wonka:acme/gadgets"
    )
    agent_runs.script = [
        _read_every_clone,
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work"]) == 0

    folder = tmp_path / "workspace" / "acme" / "tracker" / "5"
    log = read_log(folder)
    assert log["repository"] == "acme/gadgets"
    assert log["candidates"] == ["acme/gadgets", "acme/widgets"]
    assert "acme/gadgets, acme/widgets" in agent_runs.requests[0]
    assert (folder / "candidates" / "acme" / "widgets" / "app.py").is_file()
    (created,) = github.created
    assert created["slug"] == "acme/gadgets"


def test_an_issue_without_a_label_may_change_every_listed_repository(
    tracker_issue: Issue,
    cloned: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
) -> None:
    github.diagnostic_issue = _issue("wonka")
    agent_runs.script = [_read_every_clone]

    assert cli.main(["plan", TRACKER_ISSUE.url]) == 0

    folder = tmp_path / "workspace" / "acme" / "tracker" / "5"
    assert read_log(folder)["repository"] == "acme/gadgets"
    assert sorted(cloned) == ["acme/gadgets", "acme/widgets"]
    # The clone the work uses is made once the plan named its repository.
    assert not (folder / "repo").exists()


@pytest.mark.parametrize(
    ("reply", "problem"),
    [
        (PLAN, "`## Repository` names nothing"),
        ("## Repository\nother/repo\n\n" + PLAN, "names other/repo"),
        (
            "## Split\n### Add it\nRepository: other/repo\n"
            "Acceptance criteria:\n- Done.\n",
            "'Add it' names other/repo",
        ),
    ],
)
def test_a_plan_naming_no_candidate_repository_is_not_kept(
    tracker_issue: Issue,
    cloned: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
    reply: str,
    problem: str,
) -> None:
    github.diagnostic_issue = _issue(
        "wonka", "wonka:acme/widgets", "wonka:acme/gadgets"
    )
    agent_runs.script = [lambda tools: reply]

    with pytest.raises(ValueError, match=re.escape(problem)):
        plan_command.plan_issue(TRACKER_ISSUE)

    folder = tmp_path / "workspace" / "acme" / "tracker" / "5"
    assert not (folder / "plan.md").exists()


def test_a_split_across_listed_repositories_is_kept_and_not_carried_out(
    tracker_issue: Issue,
    cloned: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.diagnostic_issue = _issue(
        "wonka", "wonka:acme/widgets", "wonka:acme/gadgets"
    )
    agent_runs.script = [
        lambda tools: (
            "## Split\n\n### Add the parser\nRepository: acme/widgets\n"
            "Scope: Parse it.\nAcceptance criteria:\n- It parses.\n"
            "Agreements: None\n\n### Add the command\nRepository: acme/gadgets\n"
            "Scope: Print it.\nAcceptance criteria:\n- It prints.\n"
            "Agreements:\n- The format.\nAfter: Add the parser\n"
        )
    ]

    github.filed_issues_listed = False

    assert cli.main(["work"]) == 0

    assert "splits the issue into these sub-issues" in capsys.readouterr().out
    status = github.status()
    assert "### Wonka: Split into sub-issues" in status
    assert "| acme/widgets | open |" in status
    assert "| acme/gadgets | open |" in status
    assert github.created == []
    # Both are filed in the issue's repository; each changes its piece's.
    assert [issue["slug"] for issue in github.created_issues] == [
        "acme/tracker",
        "acme/tracker",
    ]
    parser, command = (issue["reference"] for issue in github.created_issues)
    assert candidate_repositories(_issue(reference=parser)) == ("acme/widgets",)
    # A sub-issue's own `wonka:` label does not move it.
    labelled = _issue("wonka:acme/widgets", reference=command)
    assert candidate_repositories(labelled) == ("acme/gadgets",)
    assert new_issue_log(labelled)["repository"] == "acme/gadgets"


def test_the_limit_counts_the_pull_requests_of_the_repository_changed(
    tracker_issue: Issue,
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure("max_open_pull_requests = 1\n")
    github.pull_requests_by_repository = {
        "acme/widgets": [
            PullRequest(3, "https://github.com/acme/widgets/pull/3", branch="wonka/9-x")
        ],
    }
    worked: list[IssueReference] = []
    monkeypatch.setattr(
        work_command,
        "_work_on",
        lambda github, reference: worked.append(reference) or 0,
    )

    assert cli.main(["work"]) == 0

    assert worked == []
    assert "open in acme/widgets" in capsys.readouterr().out


def test_issues_in_review_follow_their_branches_into_the_tracker(
    tracker_issue: Issue, github: FakeGitHub, tmp_path: Path
) -> None:
    workspace = IssueWorkspace.for_issue(tmp_path / "workspace", TRACKER_ISSUE)
    workspace.root.mkdir(parents=True)
    workspace.write_log(
        new_log("acme/widgets", {"url": TRACKER_ISSUE.url, "number": 5, "title": "x"})
    )
    stranger = IssueReference("other", "tracker", 1)
    github.by_repository = {
        "acme/tracker": [LabelledIssue(TRACKER_ISSUE)],
        "other/tracker": [LabelledIssue(stranger)],
    }
    github.pull_requests_by_repository = {
        "acme/widgets": [
            PullRequest(3, "", branch="wonka/acme/tracker/5-add-it"),
            # Wonka never took this issue, so its branch leads nowhere.
            PullRequest(4, "", branch="wonka/other/tracker/1-add-it"),
        ],
    }

    assert in_review.issues_in_review(github, "acme/widgets") == [TRACKER_ISSUE]  # type: ignore[arg-type]


def test_a_review_on_a_tracker_issue_s_branch_routes_to_the_tracker_issue(
    github: FakeGitHub, tmp_path: Path
) -> None:
    workspace = IssueWorkspace.for_issue(tmp_path / "workspace", TRACKER_ISSUE)
    workspace.root.mkdir(parents=True)
    workspace.write_log(
        new_log("acme/widgets", {"url": TRACKER_ISSUE.url, "number": 5, "title": "x"})
    )
    router = Router(github, "wonka", "wonka/", None, lambda slug: [])  # type: ignore[arg-type]

    def review(branch: str) -> list[IssueReference]:
        return router.route(
            "pull_request_review",
            {
                "action": "submitted",
                "repository": {"full_name": "acme/widgets"},
                "pull_request": {"head": {"ref": branch}},
            },
        )

    assert review("wonka/acme/tracker/5-add-it") == [TRACKER_ISSUE]
    assert review("wonka/other/tracker/1-add-it") == []

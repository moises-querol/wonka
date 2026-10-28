from __future__ import annotations

from pathlib import Path
from subprocess import CompletedProcess

import pytest
from helpers import (
    FakeAgentRuns,
    FakeGitHub,
    configure,
    git,
    read_log,
    verdict,
    writes,
)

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
from wonka.targets import branch_issue, branch_stem, changes, code_repository
from wonka.work import command as work_command
from wonka.workspace import IssueWorkspace, new_log

TRACKER_ISSUE = IssueReference("acme", "tracker", 5)


def _issue(*labels: str, reference: IssueReference = TRACKER_ISSUE) -> Issue:
    return Issue(reference, "Add a feature", "Please add it.", (), labels)


def test_without_code_repositories_an_issue_changes_its_own_repository() -> None:
    assert code_repository(_issue("wonka:acme/widgets")) == "acme/tracker"


@pytest.mark.parametrize(
    ("listed", "labels", "chosen"),
    [
        # The label names one of the listed repositories.
        (
            ["acme/widgets", "acme/gadgets"],
            ["wonka", "wonka:acme/gadgets"],
            "acme/gadgets",
        ),
        # Without a label, the only repository listed.
        (["acme/widgets"], ["wonka"], "acme/widgets"),
        # Without a label, the issue's own repository when it is listed.
        (["acme/widgets", "acme/tracker"], ["wonka"], "acme/tracker"),
    ],
)
def test_the_repository_to_change_comes_from_the_label_or_the_list(
    listed: list[str], labels: list[str], chosen: str
) -> None:
    configure(f"[github]\ncode_repositories = {listed!r}\n".replace("'", '"'))

    assert code_repository(_issue(*labels)) == chosen


@pytest.mark.parametrize(
    ("labels", "problem"),
    [
        ([], "Give it one of the labels `wonka:acme/widgets`, `wonka:acme/gadgets`."),
        (["wonka:other/repo"], "names other/repo to change, which [github]"),
        (["wonka:acme/widgets", "wonka:acme/gadgets"], "names several repositories"),
    ],
)
def test_an_issue_that_names_no_listed_repository_is_refused(
    labels: list[str], problem: str
) -> None:
    configure('[github]\ncode_repositories = ["acme/widgets", "acme/gadgets"]\n')

    with pytest.raises(ValueError, match=problem.replace("[", r"\[")):
        code_repository(_issue(*labels))


def test_the_target_label_follows_the_configured_label() -> None:
    configure(
        '[github]\nlabel = "bot"\n'
        'code_repositories = ["acme/widgets", "acme/gadgets"]\n'
    )

    assert code_repository(_issue("bot:acme/gadgets")) == "acme/gadgets"
    with pytest.raises(ValueError, match="`bot:acme/widgets`"):
        code_repository(_issue("wonka:acme/gadgets"))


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


def test_a_malformed_code_repositories_entry_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\ncode_repositories = ["widgets"]\n')

    with pytest.raises(SystemExit, match="2"):
        cli.main(["work"])

    assert "[github] code_repositories has 'widgets'" in capsys.readouterr().err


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
        "[github]\nrequire_approval = false\n"
        'repositories = ["acme/tracker"]\n'
        'code_repositories = ["acme/widgets", "acme/gadgets"]\n'
    )
    issue = _issue("wonka", "wonka:acme/widgets")
    github.diagnostic_issue = issue
    github.labelled = [LabelledIssue(TRACKER_ISSUE)]

    class PlanGitHub:
        def __init__(self, account: object) -> None:
            pass

        def issue(self, reference: IssueReference) -> Issue:
            return github.diagnostic_issue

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
        lambda tools: "# Plan\n",
        writes("feature.py"),
        verdict(),
        lambda tools: "Clean.",
    ]

    assert cli.main(["work"]) == 0

    workspace = tmp_path / "workspace"
    log = read_log(workspace / "acme" / "tracker" / "5" / "plan.md")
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
    assert (workspace / "acme" / "widgets" / "baseline").is_file()
    assert not (workspace / "acme" / "tracker" / "baseline").exists()
    # The status comment stays on the issue.
    assert "<!-- wonka:status -->" in github.status()


def test_the_repository_is_kept_once_work_started(
    tracker_issue: Issue,
    cloned: list[str],
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    tmp_path: Path,
) -> None:
    agent_runs.script = [lambda tools: "# Plan\n"]
    cli.main(["plan", TRACKER_ISSUE.url])
    github.diagnostic_issue = _issue("wonka", "wonka:acme/gadgets")

    cli.main(["plan", TRACKER_ISSUE.url])

    log = read_log(tmp_path / "workspace" / "acme" / "tracker" / "5" / "plan.md")
    assert log["repository"] == "acme/widgets"
    assert set(cloned) == {"acme/widgets"}


def test_an_issue_naming_no_repository_fails_without_a_log(
    tracker_issue: Issue,
    cloned: list[str],
    github: FakeGitHub,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    github.diagnostic_issue = _issue("wonka")

    assert cli.main(["work"]) == 1

    assert "does not say which repository to change" in capsys.readouterr().err
    assert not (tmp_path / "workspace" / "acme" / "tracker" / "5" / "log.json").exists()
    assert cloned == []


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

    assert work_command.issues_in_review(github, "acme/widgets") == [TRACKER_ISSUE]  # type: ignore[arg-type]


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

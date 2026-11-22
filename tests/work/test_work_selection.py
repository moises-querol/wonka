from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from helpers import (
    FakeGitHub,
    FakePodman,
    configure,
    container,
    printed,
)

from wonka import cli
from wonka.git import (
    GitError,
    IssueReference,
    LabelledIssue,
)
from wonka.work import command as work_command

ISSUE = IssueReference("acme", "widgets", 42)


def test_no_selection_names_both_settings(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["work"]) == 1

    error = capsys.readouterr().err
    assert "[github] repositories" in error
    assert "[github] org" in error
    assert github.listed == []
    assert github.searched == []


def test_work_removes_a_leftover_container_before_it_lists_issues(
    fake_podman: FakePodman,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[toolchains.python]\nimage = "wonka-python"\n')
    fake_podman.containers = [container("abc", "acme/widgets/42")]

    assert cli.main(["work", "acme/widgets"]) == 0

    assert len(fake_podman.listings) == 1
    assert fake_podman.removed == ["abc"]
    assert "Removed leftover container abc of issue acme/widgets/42" in printed(
        capsys.readouterr().out
    )


def test_work_starts_when_podman_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(arguments: list[str], **kwargs: object) -> object:
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr(subprocess, "run", missing)

    assert cli.main(["work", "acme/widgets"]) == 0


def test_explicit_repository_precedes_both_settings(github: FakeGitHub) -> None:
    configure('[github]\nrepositories = ["other/gadgets"]\norg = "acme"\n')

    assert cli.main(["work", "acme/widgets"]) == 0

    assert github.listed == [("acme/widgets", "wonka")]
    assert github.searched == []


def test_repositories_precede_the_organisation_in_their_order(
    github: FakeGitHub,
) -> None:
    configure(
        '[github]\nrepositories = ["other/gadgets", "acme/widgets"]\norg = "acme"\n'
    )

    assert cli.main(["work"]) == 0

    assert github.listed == [("other/gadgets", "wonka"), ("acme/widgets", "wonka")]
    assert github.searched == []


def test_a_malformed_repositories_entry_stops_before_any_repository_work(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[github]\nrepositories = ["acme/widgets", "not-a-repository"]\n')

    with pytest.raises(SystemExit, match="2"):
        cli.main(["work"])

    error = capsys.readouterr().err
    assert "[github] repositories has 'not-a-repository'" in error
    assert github.listed == []


def test_no_issue_in_any_selected_repository_prints_one_message(
    github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    configure('[github]\nrepositories = ["acme/widgets", "other/gadgets"]\n')
    github.labelled = []

    assert cli.main(["work"]) == 0

    assert printed(capsys.readouterr().out) == ["No open issues labelled 'wonka'."]


def test_organisation_search_groups_sorts_and_keeps_blockers_lazy(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(work_command, "_work_on", lambda github, reference: 0)
    configure('[github]\norg = "acme"\n')
    older = IssueReference("acme", "widgets", 8)
    same_time_lower = IssueReference("acme", "widgets", 2)
    github.labelled = [
        LabelledIssue(ISSUE, created_at="2026-10-15T00:00:00Z"),
        LabelledIssue(IssueReference("acme", "gadgets", 5)),
        LabelledIssue(older, created_at="2026-10-14T00:00:00Z"),
        LabelledIssue(same_time_lower, created_at="2026-10-14T00:00:00Z"),
    ]

    assert cli.main(["work"]) == 0

    assert github.searched == [("acme", "wonka")]
    assert github.listed == []
    assert github.blocking_lookups == []
    assert printed(capsys.readouterr().out) == [
        f"Issue {IssueReference('acme', 'gadgets', 5).url}",
        f"Issue {same_time_lower.url}",
        f"Issue {older.url}",
        f"Issue {ISSUE.url}",
    ]


def test_repository_listing_failure_does_not_stop_later_work(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(work_command, "_work_on", lambda github, reference: 0)
    configure('[github]\nrepositories = ["acme/broken", "acme/widgets"]\n')
    github.listing_errors["acme/broken"] = GitError("listing failed")
    github.by_repository["acme/widgets"] = [LabelledIssue(ISSUE)]

    assert cli.main(["work"]) == 1

    output = capsys.readouterr()
    assert "listing failed" in output.err
    assert github.listed == [("acme/broken", "wonka"), ("acme/widgets", "wonka")]
    assert printed(output.out) == [f"Issue {ISSUE.url}"]


def test_organisation_search_failure_is_reported(
    github: FakeGitHub,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure('[github]\norg = "acme"\n')
    github.search_error = GitError("search failed")

    assert cli.main(["work"]) == 1

    output = capsys.readouterr()
    assert "search failed" in output.err
    assert "No open issues" not in output.out


def test_each_selected_repository_keeps_its_workspace_and_lessons(
    github: FakeGitHub,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    configure('[github]\nrepositories = ["acme/widgets", "other/gadgets"]\n')
    github.by_repository = {
        "acme/widgets": [LabelledIssue(ISSUE)],
        "other/gadgets": [LabelledIssue(IssueReference("other", "gadgets", 9))],
    }
    seen: list[tuple[IssueReference, Path]] = []
    monkeypatch.setattr(
        work_command,
        "_work_on",
        lambda github, reference: (
            seen.append((reference, work_command.workspace_root())) or 0
        ),
    )

    assert cli.main(["work"]) == 0

    assert [reference for reference, _root in seen] == [
        ISSUE,
        IssueReference("other", "gadgets", 9),
    ]
    for owner, name, number in (("acme", "widgets", 42), ("other", "gadgets", 9)):
        slug = f"{owner}/{name}"
        workspace = work_command.IssueWorkspace.for_issue(
            tmp_path / "workspace", IssueReference(owner, name, number)
        )
        assert workspace.root == tmp_path / "workspace" / Path(slug) / str(number)
        assert workspace.lessons(slug) == (
            tmp_path / "workspace" / Path(slug) / "lessons"
        )

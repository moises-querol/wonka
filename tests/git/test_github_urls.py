from __future__ import annotations

import pytest

from wonka.git import (
    GitHubHost,
    IssueReference,
    RepositoryReference,
)


def test_parse_issue_url() -> None:
    reference = IssueReference.parse(
        "https://github.com/acme/widgets/issues/42#issuecomment-1"
    )

    assert reference == IssueReference("acme", "widgets", 42)
    assert reference.slug == "acme/widgets"
    assert reference.url == "https://github.com/acme/widgets/issues/42"
    assert reference.clone_url == "https://github.com/acme/widgets.git"


@pytest.mark.parametrize(
    "url",
    [
        "design.md",
        "https://github.com/acme/widgets/pull/42",
        "https://gitlab.com/acme/widgets/issues/42",
        "https://github.com/../widgets/issues/42",
        "https://github.com/acme/../issues/42",
    ],
)
def test_parse_rejects_other_urls(url: str) -> None:
    with pytest.raises(ValueError, match="Not a GitHub issue URL"):
        IssueReference.parse(url)


@pytest.mark.parametrize(
    "web_url", ["https://octocorp.ghe.com", "https://ghe.example.com"]
)
def test_enterprise_issue_and_repository_urls(web_url: str) -> None:
    host = GitHubHost(web_url)
    issue = IssueReference.parse(f"{web_url}/acme/widgets/issues/42", host)
    repository = RepositoryReference.parse(f"{web_url}/acme/widgets.git/", host)

    assert issue.url == f"{web_url}/acme/widgets/issues/42"
    assert issue.clone_url == f"{web_url}/acme/widgets.git"
    assert repository.clone_url == f"{web_url}/acme/widgets.git"


def test_wrong_host_error_names_the_expected_host() -> None:
    host = GitHubHost("https://ghe.example.com")

    with pytest.raises(ValueError, match=r"ghe\.example\.com"):
        IssueReference.parse("https://github.com/acme/widgets/issues/42", host)
    with pytest.raises(ValueError, match=r"ghe\.example\.com"):
        RepositoryReference.parse("https://github.com/acme/widgets", host)


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/acme/widgets",
        "https://github.com/acme/widgets/",
        "https://github.com/acme/widgets.git",
        "https://github.com/acme/widgets.git/",
    ],
)
def test_parse_repository_url(url: str) -> None:
    reference = RepositoryReference.parse(url)

    assert reference == RepositoryReference("acme", "widgets")
    assert reference.slug == "acme/widgets"
    assert reference.clone_url == "https://github.com/acme/widgets.git"


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.com/acme/widgets",
        "git@github.com:acme/widgets.git",
        "https://github.com/acme",
        "https://github.com/acme/widgets/issues",
        "https://github.com/../widgets",
        "https://github.com/acme/..",
        "https://github.com/acme/widgets/tree/main",
    ],
)
def test_parse_repository_rejects_other_urls(url: str) -> None:
    with pytest.raises(ValueError, match="Not a GitHub repository URL"):
        RepositoryReference.parse(url)

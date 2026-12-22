from __future__ import annotations

import re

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


GITHUB_COM = GitHubHost()
ENTERPRISE = GitHubHost("https://github.example.com")
# An enterprise host served under a path of its web server.
PREFIXED = GitHubHost("https://acme.example.com/github")
HOSTS = [GITHUB_COM, ENTERPRISE, PREFIXED]


@pytest.mark.parametrize("host", HOSTS, ids=lambda host: host.web_url)
@pytest.mark.parametrize(
    "text",
    [
        "acme/widgets#42",
        "acme/widgets/42",
        " acme/widgets#42 ",
        "{web_url}/acme/widgets/issues/42",
        "{web_url}/acme/widgets/issues/42#issuecomment-1",
    ],
)
def test_read_issue_in_short_form_or_as_a_url_on_the_host(
    host: GitHubHost, text: str
) -> None:
    reference = IssueReference.read(text.format(web_url=host.web_url), host)

    assert reference == IssueReference("acme", "widgets", 42, host)
    assert reference.url == f"{host.web_url}/acme/widgets/issues/42"
    assert reference.clone_url == f"{host.web_url}/acme/widgets.git"


@pytest.mark.parametrize(
    "text",
    [
        "acme/widgets#x",
        "acme/widgets#",
        "./widgets#1",
        "acme/..#1",
        "acme/widgets/issues",
        "acme/widgets",
        "acme#1",
        "https://github.example.com/acme/widgets/pull/42",
        "https://github.example.com/../widgets/issues/42",
    ],
)
def test_read_issue_refuses_other_text_naming_both_forms(text: str) -> None:
    expected = (
        f"Not an issue on https://github.example.com: {text}. Expected "
        "<owner>/<repository>#<number> or "
        "https://github.example.com/<owner>/<repository>/issues/<number>."
    )

    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        IssueReference.read(text, ENTERPRISE)


def test_read_issue_refuses_a_url_on_another_host_naming_both() -> None:
    url = "https://github.com/acme/widgets/issues/42"

    with pytest.raises(
        ValueError, match=re.escape(f"on https://github.example.com: {url}.")
    ):
        IssueReference.read(url, ENTERPRISE)


def test_parse_takes_only_a_full_issue_url() -> None:
    with pytest.raises(ValueError, match="Not a GitHub issue URL"):
        IssueReference.parse("acme/widgets#42")


@pytest.mark.parametrize("host", HOSTS, ids=lambda host: host.web_url)
@pytest.mark.parametrize(
    "text",
    [
        "acme/widgets",
        " acme/widgets ",
        "{web_url}/acme/widgets",
        "{web_url}/acme/widgets/",
        "{web_url}/acme/widgets.git",
        "{web_url}/acme/widgets.git/",
    ],
)
def test_read_repository_in_short_form_or_as_a_url_on_the_host(
    host: GitHubHost, text: str
) -> None:
    reference = RepositoryReference.read(text.format(web_url=host.web_url), host)

    assert reference == RepositoryReference("acme", "widgets", host)
    assert reference.slug == "acme/widgets"
    assert reference.clone_url == f"{host.web_url}/acme/widgets.git"


@pytest.mark.parametrize(
    "text",
    [
        "https://gitlab.com/acme/widgets",
        "https://github.com/acme/widgets",
        "git@github.com:acme/widgets.git",
        "acme",
        "./widgets",
        "acme/..",
        "acme/widgets#42",
        "https://github.example.com/acme",
        "https://github.example.com/acme/widgets/issues",
        "https://github.example.com/../widgets",
        "https://github.example.com/acme/widgets/tree/main",
    ],
)
def test_read_repository_refuses_other_text_naming_both_forms(text: str) -> None:
    expected = (
        f"Not a repository on https://github.example.com: {text}. Expected "
        "<owner>/<repository> or https://github.example.com/<owner>/<repository>."
    )

    with pytest.raises(ValueError, match=f"^{re.escape(expected)}$"):
        RepositoryReference.read(text, ENTERPRISE)

"""The inbox's data: the stored issues that wait for a person."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from wonka.dashboard.inbox import Inbox, inbox
from wonka.git import GITHUB_COM, IssueReference
from wonka.store import SchemaChangedError, Store, open_store
from wonka.workspace.log import LOG_VERSION

PULL_REQUEST = {"number": 9, "url": "https://github.com/acme/widgets/pull/9"}


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return open_store(tmp_path / "workspace")


def save(store: Store, number: int, slug: str = "acme/widgets", **fields: Any) -> None:
    """Save a valid log of issue `number`, with `fields` over its defaults."""
    log: dict[str, Any] = {
        "version": LOG_VERSION,
        "repository": slug,
        "issue": {
            "url": f"https://github.com/{slug}/issues/{number}",
            "number": number,
            "title": f"Issue {number}",
        },
        "status": "planned",
        "runs": [],
        **fields,
    }
    store.save_log(IssueReference.from_slug(slug, number, GITHUB_COM), log)


def waiting(since: str, situation: str = "attention") -> dict[str, str]:
    return {
        "situation": situation,
        "phase": f"{situation} phase",
        "next_step": "Comment `/wonka apply` to go on.",
        "since": since,
    }


def test_no_database_is_an_empty_inbox_and_stays_absent(tmp_path: Path) -> None:
    store = open_store(tmp_path / "workspace")

    assert inbox(store) == Inbox(entries=[])
    assert not store.exists()


def test_waiting_issues_of_every_repository_come_oldest_first(store: Store) -> None:
    save(store, 1, waiting=waiting("2026-12-03T10:00:00+00:00"))
    save(store, 2)
    save(store, 3, waiting=None)
    save(
        store,
        4,
        slug="acme/gadgets",
        waiting=waiting("2026-12-03T09:00:00+01:00", "refused"),
    )
    save(store, 5, slug="acme/tools", waiting=waiting("2026-12-02T10:00:00+00:00"))

    entries = inbox(store).entries

    assert [(entry.slug, entry.number) for entry in entries] == [
        ("acme/tools", 5),
        ("acme/gadgets", 4),
        ("acme/widgets", 1),
    ]
    gadget = entries[1]
    assert (gadget.title, gadget.situation, gadget.phase) == (
        "Issue 4",
        "refused",
        "refused phase",
    )
    assert gadget.next_step == "Comment `/wonka apply` to go on."
    assert gadget.since == "2026-12-03T09:00:00+01:00"


def test_an_entry_links_to_its_pull_request_or_else_to_its_issue(
    store: Store,
) -> None:
    save(store, 1, waiting=waiting("2026-12-01T10:00:00+00:00"))
    save(
        store,
        2,
        waiting=waiting("2026-12-02T10:00:00+00:00"),
        pull_request=PULL_REQUEST,
        status="pr_open",
    )

    first, second = inbox(store).entries

    issue_url = "https://github.com/acme/widgets/issues/1"
    assert (first.url, first.issue_url) == (issue_url, issue_url)
    assert second.url == PULL_REQUEST["url"]
    assert second.issue_url == "https://github.com/acme/widgets/issues/2"


def test_an_issue_whose_log_has_no_url_links_to_its_github_page(
    store: Store,
) -> None:
    save(store, 1, issue={"title": "Fix it"}, waiting=waiting("2026-12-01T10:00:00"))

    (entry,) = inbox(store).entries

    assert entry.url == entry.issue_url == "https://github.com/acme/widgets/issues/1"
    assert entry.title == "Fix it"


@pytest.mark.parametrize("status", ["merged", "closed"])
def test_a_finished_issue_never_waits(store: Store, status: str) -> None:
    save(store, 1, status=status, waiting=waiting("2026-12-01T10:00:00+00:00"))

    assert inbox(store).entries == []


@pytest.mark.parametrize(
    "log",
    [
        {"version": LOG_VERSION + 1, "status": "planned"},
        {"version": LOG_VERSION, "status": "planned", "waiting": "stuck"},
        {"version": LOG_VERSION, "status": "planned", "waiting": {"phase": "x"}},
        {
            "version": LOG_VERSION,
            "status": "planned",
            "waiting": waiting("yesterday"),
        },
        {
            "version": LOG_VERSION + 1,
            "status": "planned",
            "waiting": waiting("2026-12-01T09:00:00+00:00"),
        },
        {
            "status": "planned",
            "waiting": waiting("2026-12-01T09:00:00+00:00"),
        },
        {
            "version": LOG_VERSION,
            "status": "planned",
            "waiting": {"situation": "attention", "since": "2026-12-01T09:00:00"},
        },
    ],
)
def test_a_bad_log_is_left_out_and_spares_the_others(
    store: Store, log: dict[str, Any]
) -> None:
    store.save_log(IssueReference.from_slug("acme/widgets", 1, GITHUB_COM), log)
    save(store, 2, waiting=waiting("2026-12-01T10:00:00+00:00"))

    assert [entry.number for entry in inbox(store).entries] == [2]


def test_a_missing_log_is_left_out(store: Store) -> None:
    store.save_plan(IssueReference.from_slug("acme/widgets", 1, GITHUB_COM), "# Plan")
    save(store, 2, waiting=waiting("2026-12-01T10:00:00+00:00"))

    assert [entry.number for entry in inbox(store).entries] == [2]


def test_a_schema_change_is_the_inbox_s_error(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    save(store, 1, waiting=waiting("2026-12-01T10:00:00+00:00"))

    def changed(*_: object, **__: object) -> None:
        raise SchemaChangedError("wonka.db has schema revision 9.")

    monkeypatch.setattr(store, "waiting_issues", changed)

    assert inbox(store) == Inbox(
        entries=[], error="wonka.db has schema revision 9. Restart the dashboard."
    )


def test_no_log_is_read_whole(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    """The store's columns hold every field an entry shows."""
    save(store, 1, waiting=waiting("2026-12-01T10:00:00+00:00"))
    save(store, 2)
    save(store, 3, "acme/gadgets", waiting=waiting("2026-12-02T10:00:00+00:00"))
    read: list[IssueReference] = []
    log = store.log

    def spy(issue: IssueReference) -> dict[str, object] | None:
        read.append(issue)
        return log(issue)

    monkeypatch.setattr(store, "log", spy)

    assert [entry.number for entry in inbox(store).entries] == [1, 3]
    assert read == []

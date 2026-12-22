from __future__ import annotations

import pytest

from wonka.git import IssueReference
from wonka.store import Lesson, Store

ISSUE = IssueReference("acme", "widgets", 42)
OTHER = IssueReference("acme", "widgets", 7)
CHILD = IssueReference("acme", "widgets", 43)
GRANDCHILD = IssueReference("acme", "widgets", 44)
UPDATED = "2026-01-01T00:00:00+00:00"


def _learn_from(store: Store, source: IssueReference) -> None:
    store.add_lessons(
        "acme/widgets",
        "implement",
        lambda _: [Lesson(f"- Always {source.number}.", "learned", source)],
    )


def test_a_new_store_holds_no_issue(store: Store) -> None:
    assert store.issues() == []
    assert store.log(ISSUE) is None
    assert store.plan(ISSUE) is None


def test_a_saved_log_reads_back_as_the_same_json_object(store: Store) -> None:
    log: dict[str, object] = {
        "status": "implementing",
        "updated_at": UPDATED,
        "runs": [{"run": 1, "rounds": []}],
    }

    store.save_log(ISSUE, log)

    assert store.log(ISSUE) == log
    assert store.log(OTHER) is None


def test_saving_a_log_replaces_the_previous_one(store: Store) -> None:
    store.save_log(ISSUE, {"status": "new", "branch": "wonka/42"})
    store.save_log(ISSUE, {"status": "planned", "updated_at": UPDATED})

    assert store.log(ISSUE) == {"status": "planned", "updated_at": UPDATED, "runs": []}


def test_the_plan_is_kept_apart_from_the_log(store: Store) -> None:
    store.save_log(ISSUE, {"status": "new", "updated_at": UPDATED})
    store.save_plan(ISSUE, "# Plan\n")
    store.save_plan(ISSUE, "# Edited plan\n")

    assert store.plan(ISSUE) == "# Edited plan\n"
    log = store.log(ISSUE)
    assert log is not None
    # Saving the plan is a change to the issue.
    assert str(log.pop("updated_at")) > UPDATED
    assert log == {"status": "new", "runs": []}


def test_issues_are_listed_by_repository_then_number(store: Store) -> None:
    store.save_log(ISSUE, {"status": "new"})
    store.save_plan(OTHER, "plan")
    store.save_plan(IssueReference("acme", "gadgets", 100), "plan")
    store.save_log(IssueReference("zeta", "app", 1), {"status": "new"})

    assert store.issues() == [
        ("acme/gadgets", 100),
        ("acme/widgets", 7),
        ("acme/widgets", 42),
        ("zeta/app", 1),
    ]


def test_issues_of_one_repository_leave_out_the_others(store: Store) -> None:
    store.save_log(ISSUE, {"status": "new"})
    store.save_plan(OTHER, "plan")
    store.save_plan(IssueReference("acme", "gadgets", 100), "plan")
    store.save_log(IssueReference("acme", "widgets-two", 1), {"status": "new"})

    assert store.issues("acme/widgets") == [("acme/widgets", 7), ("acme/widgets", 42)]
    assert store.issues("acme/missing") == []


def test_issues_of_different_hosts_with_the_same_name_are_one(store: Store) -> None:
    """An issue is named by its repository and number, whatever its host."""
    store.save_plan(ISSUE, "plan")

    assert store.plan(IssueReference.from_slug("acme/widgets", 42, ISSUE.host)) == (
        "plan"
    )


def test_forgetting_an_issue_deletes_its_log_and_plan(store: Store) -> None:
    store.save_log(ISSUE, {"status": "merged"})
    store.save_plan(ISSUE, "plan")
    store.save_log(OTHER, {"status": "new"})

    store.forget(ISSUE)

    assert store.log(ISSUE) is None
    assert store.plan(ISSUE) is None
    assert store.issues() == [("acme/widgets", 7)]


def test_an_issue_with_only_a_parent_is_not_listed(store: Store) -> None:
    store.save_log(ISSUE, {"status": "new"})
    store.set_parent(CHILD, ISSUE)

    assert store.issues() == [("acme/widgets", 42)]


def test_forgetting_a_parent_forgets_its_sub_issues(store: Store) -> None:
    store.save_log(ISSUE, {"status": "closed"})
    store.save_log(CHILD, {"status": "merged"})
    store.save_plan(GRANDCHILD, "plan")
    store.set_parent(CHILD, ISSUE)
    store.set_parent(GRANDCHILD, CHILD)
    store.save_log(OTHER, {"status": "new"})

    store.forget(ISSUE)

    assert store.issues() == [("acme/widgets", 7)]
    assert store.log(CHILD) is None
    assert store.plan(GRANDCHILD) is None


def test_forgetting_a_sub_issue_keeps_its_parent(store: Store) -> None:
    store.save_log(ISSUE, {"status": "new"})
    store.save_log(CHILD, {"status": "new"})
    store.set_parent(CHILD, ISSUE)

    store.forget(CHILD)

    assert store.issues() == [("acme/widgets", 42)]


def test_forgetting_a_lesson_source_keeps_the_lesson_naming_it(store: Store) -> None:
    store.save_log(ISSUE, {"status": "merged"})
    _learn_from(store, ISSUE)

    store.forget(ISSUE)

    assert store.issues() == []
    assert store.log(ISSUE) is None
    assert [lesson.source for lesson in store.lessons("acme/widgets", "implement")] == [
        ISSUE
    ]


def test_a_forgotten_source_sub_issue_keeps_its_parent_too(store: Store) -> None:
    """A child a lesson names stays, so its parent stays as its parent."""
    store.save_log(ISSUE, {"status": "new"})
    store.save_log(CHILD, {"status": "new"})
    store.set_parent(CHILD, ISSUE)
    _learn_from(store, CHILD)

    store.forget(ISSUE)

    assert store.issues() == []
    assert store.log(CHILD) is None
    store.forget(CHILD)
    assert [lesson.source for lesson in store.lessons("acme/widgets", "implement")] == [
        CHILD
    ]


def test_an_issue_cannot_be_under_itself(store: Store) -> None:
    store.set_parent(CHILD, ISSUE)
    store.set_parent(GRANDCHILD, CHILD)

    with pytest.raises(ValueError, match=r"acme/widgets#42 cannot be a sub-issue"):
        store.set_parent(ISSUE, GRANDCHILD)
    with pytest.raises(ValueError, match=r"acme/widgets#42 cannot be a sub-issue"):
        store.set_parent(ISSUE, ISSUE)


def test_forgetting_an_unknown_issue_changes_nothing(store: Store) -> None:
    store.forget(ISSUE)

    assert store.issues() == []


@pytest.mark.parametrize("text", ["", "ünïcode ✓\n" * 3, "x" * 100_000])
def test_any_plan_text_reads_back_unchanged(store: Store, text: str) -> None:
    store.save_plan(ISSUE, text)

    assert store.plan(ISSUE) == text

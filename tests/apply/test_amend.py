from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from fake_github import FakeGitHub
from helpers import (
    PLAN,
    FakeAgentRuns,
    Step,
    StoredPlan,
    configure,
    fenced,
    issue_at,
    publish_first,
    read_log,
    writes,
)
from langchain.tools import BaseTool

from wonka import cli
from wonka.apply.amend import _changes, _too_large
from wonka.apply.command import plan_hash
from wonka.apply.review import SECURITY_CRITERION
from wonka.bot import REPLY_MARKER
from wonka.git import Comment
from wonka.plan.sections import (
    acceptance_criteria,
    amended,
    issue_hash,
    with_amended_criteria,
)

CRITERIA = ["The feature works", "It has a limit", "It logs", "It is documented"]
FOUR = PLAN.replace(
    "- The feature works\n", "".join(f"- {text}\n" for text in CRITERIA)
)


def _met(*criteria: str) -> Step:
    """A review that finds every criterion met, the security rules included."""

    def step(tools: dict[str, BaseTool]) -> str:
        for criterion in [*criteria, SECURITY_CRITERION]:
            tools["record_criterion"].invoke(
                {"criterion": criterion, "met": True, "evidence": "checked"}
            )
        return "Reviewed."

    return step


def _comment(
    association: str = "OWNER", author: str = "maintainer", *, bot: bool = False
) -> Comment:
    return Comment(
        1, "conversation", author, association, "Remove the limit.", "t1", bot=bot
    )


@pytest.fixture
def four(plan: StoredPlan, agent_runs: FakeAgentRuns) -> StoredPlan:
    """A plan of four criteria whose pull request is open."""
    plan.write_text(FOUR, encoding="utf-8")
    publish_first(plan, agent_runs, review=_met(*CRITERIA))
    return plan


def _comment_on(
    plan: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    answer: str,
    *criteria: str,
) -> str:
    """Run on a comment, the amendment answering as given; return the plan."""
    github.comments = [_comment()]
    agent_runs.model.answers["amend.md"] = answer
    agent_runs.script = [
        writes("feature.py", "GONE = 1\n", "Removed it."),
        _met(*(criteria or CRITERIA)),
    ]
    assert cli.main(["apply", str(plan)]) == 0
    return plan.read_text(encoding="utf-8")


def test_a_comment_that_overrules_a_criterion_changes_what_the_review_judges(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    text = _comment_on(
        four,
        agent_runs,
        github,
        "waive 2: only a daily limit is wanted\nreword 3: It logs errors\n"
        "add: The limit is gone",
        "The feature works",
        "It logs errors",
        "It is documented",
        "The limit is gone",
    )

    assert acceptance_criteria(text) == [
        "The feature works",
        "It logs errors",
        "It is documented",
        "The limit is gone",
    ]
    assert amended(text)
    assert (
        "- Waived for maintainer: It has a limit Reason: only a daily limit is wanted"
        in text
    )
    assert "- Reworded for maintainer: It logs Now: It logs errors" in text
    assert "- Added for maintainer: The limit is gone" in text
    review = agent_runs.requests[1]
    assert "The limit is gone" in review
    log = read_log(four)
    assert log["plan_sha256"] == plan_hash(text)
    run = log["runs"][-1]
    assert run["trigger"] == "pr_comments"
    assert [call["purpose"] for call in run["model_calls"]][:2] == ["triage", "amend"]
    posted = [body for _, body in github.replies]
    assert any(
        "Wonka will not merge" in body and REPLY_MARKER in body for body in posted
    )


def test_an_amendment_starts_no_second_run(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _comment_on(
        four,
        agent_runs,
        github,
        "waive 2: not wanted",
        "The feature works",
        "It logs",
        "It is documented",
    )
    runs = len(read_log(four)["runs"])
    agent_runs.forget()

    assert cli.main(["apply", str(four)]) == 0

    assert len(read_log(four)["runs"]) == runs
    assert agent_runs.requests == []


def test_most_comments_leave_the_plan_as_it_is(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    assert _comment_on(four, agent_runs, github, "none") == FOUR


def test_a_comment_that_changes_too_much_needs_a_new_plan(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    text = _comment_on(four, agent_runs, github, "waive 1: a\nwaive 2: b\nwaive 3: c")

    assert text == FOUR
    assert any("/wonka plan <guidance>" in body for _, body in github.replies)


@pytest.mark.parametrize(
    "fields",
    [{"association": "NONE"}, {"bot": True}, {"association": "NONE", "author": "ok"}],
)
def test_only_people_with_a_trusted_role_amend_the_plan(
    four: StoredPlan,
    agent_runs: FakeAgentRuns,
    github: FakeGitHub,
    fields: dict[str, Any],
) -> None:
    configure('[github]\ntrusted_logins = ["ok"]\n')
    github.comments = [_comment(**fields)]
    agent_runs.model.answers["amend.md"] = "waive 2: not wanted"
    agent_runs.script = [writes("feature.py", "GONE = 1\n"), _met(*CRITERIA)]

    assert cli.main(["apply", str(four)]) == 0

    assert four.read_text(encoding="utf-8") == FOUR
    assert "amend.md" not in [name for name, _ in agent_runs.model.calls]


def test_an_answer_changes_only_what_it_states_of_known_criteria() -> None:
    changes = _changes(
        "waive 2: because\nwaive 9: unknown\nreword 2: again\nremove 1: no\nprose",
        3,
    )

    assert changes.waived == {2: "because"}
    assert changes.reworded == {}
    assert changes.added == []


def test_a_later_amendment_keeps_the_earlier_record() -> None:
    once = with_amended_criteria(FOUR, ["The feature works"], ["First."])
    twice = with_amended_criteria(once, ["It works"], ["Second."])

    assert acceptance_criteria(twice) == ["It works"]
    assert twice.index("- First.") < twice.index("- Second.")
    assert twice.count("## Amended criteria") == 1


def test_rewording_keeps_a_criterion_so_only_waiving_counts_as_too_large() -> None:
    four_waived_of_eight = _changes(
        "waive 1: a\nwaive 2: b\nwaive 3: c\nwaive 4: d\nreword 5: e", 8
    )
    five_waived_of_eight = _changes(
        "waive 1: a\nwaive 2: b\nwaive 3: c\nwaive 4: d\nwaive 5: e", 8
    )

    assert not _too_large(four_waived_of_eight, 8)
    assert _too_large(five_waived_of_eight, 8)
    assert _too_large(_changes("waive 1: only one", 1), 1)
    assert not _too_large(_changes("waive 1: a\nadd: b", 1), 1)


def test_a_refused_criterion_stays_and_the_pull_request_says_why(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    text = _comment_on(four, agent_runs, github, "refuse 2: the limit stops abuse")

    assert text == FOUR
    assert not amended(text)
    posted = [body for _, body in github.replies]
    assert any(
        "These criteria stay, since they concern security" in body
        and "- It has a limit Reason: the limit stops abuse" in body
        and "Wonka will not merge" not in body
        for body in posted
    )


def test_a_refused_criterion_stays_beside_one_a_comment_waives(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    text = _comment_on(
        four,
        agent_runs,
        github,
        "waive 4: not documented yet\nrefuse 2: the limit stops abuse",
        "The feature works",
        "It has a limit",
        "It logs",
    )

    assert acceptance_criteria(text) == [
        "The feature works",
        "It has a limit",
        "It logs",
    ]
    assert "- Waived for maintainer: It is documented" in text
    assert "It has a limit Reason" not in text
    posted = [body for _, body in github.replies]
    assert any(
        "Wonka will not merge" in body
        and "- It has a limit Reason: the limit stops abuse" in body
        for body in posted
    )


@pytest.mark.parametrize(
    "answer", ["waive 2: slow\nrefuse 2: secret", "refuse 2: secret\nreword 2: less"]
)
def test_refusing_to_change_a_criterion_wins_over_changing_it(answer: str) -> None:
    changes = _changes(answer, 3)

    assert changes.kept == {2: "secret"}
    assert changes.waived == {}
    assert changes.reworded == {}


def _edit_issue(github: FakeGitHub, association: str = "OWNER") -> None:
    """The issue's owner narrows it: the limit is no longer wanted."""
    github.diagnostic_issue = replace(
        github.diagnostic_issue,
        body="Please add the feature, with no limit.",
        author="maintainer",
        association=association,
    )


def _amend_requests(agent_runs: FakeAgentRuns) -> list[str]:
    return [request for name, request in agent_runs.model.calls if name == "amend.md"]


def test_the_plan_records_the_issue_body_it_read(four: StoredPlan) -> None:
    assert read_log(four)["issue_sha256"] == issue_hash("Please add the feature.")


def test_an_unedited_issue_is_not_sent_to_the_amendment(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _comment_on(four, agent_runs, github, "none")

    (request,) = _amend_requests(agent_runs)
    assert "<issue_body" not in request
    assert "Remove the limit." in request


def test_an_owners_edit_to_the_issue_waives_what_it_no_longer_asks(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _edit_issue(github)
    agent_runs.model.answers["amend.md"] = "waive 2: the issue dropped the limit"

    assert cli.main(["apply", str(four)]) == 0

    (request,) = _amend_requests(agent_runs)
    assert fenced(request, "issue_body") == "Please add the feature, with no limit."
    text = four.read_text(encoding="utf-8")
    assert acceptance_criteria(text) == [
        "The feature works",
        "It logs",
        "It is documented",
    ]
    assert "- Waived for the edited issue: It has a limit" in text
    assert any(
        "changed for the edited issue, so Wonka will not merge" in body
        for _, body in github.replies
    )
    assert read_log(four)["issue_sha256"] == issue_hash(
        "Please add the feature, with no limit."
    )

    assert cli.main(["apply", str(four)]) == 0

    assert len(_amend_requests(agent_runs)) == 1


def test_a_plan_made_before_the_hash_takes_the_issue_as_it_is_now(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    workspace = issue_at(four.parent)
    log = read_log(four)
    del log["issue_sha256"]
    updated_at = log["updated_at"]
    workspace.store.save_log(workspace.issue, log)

    assert cli.main(["apply", str(four)]) == 0

    log = read_log(four)
    assert log["issue_sha256"] == issue_hash("Please add the feature.")
    assert log["updated_at"] == updated_at
    assert _amend_requests(agent_runs) == []
    _edit_issue(github)
    agent_runs.model.answers["amend.md"] = "waive 2: the issue dropped the limit"

    assert cli.main(["apply", str(four)]) == 0

    (request,) = _amend_requests(agent_runs)
    assert fenced(request, "issue_body") == "Please add the feature, with no limit."


def test_an_edit_by_an_untrusted_author_is_not_read(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _edit_issue(github, association="NONE")
    agent_runs.model.answers["amend.md"] = "waive 2: the issue dropped the limit"

    assert cli.main(["apply", str(four)]) == 0

    assert _amend_requests(agent_runs) == []
    assert four.read_text(encoding="utf-8") == FOUR


def test_a_comment_alone_never_drops_a_security_criterion(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    text = _comment_on(four, agent_runs, github, "drop 2: the limit is gone")

    assert text == FOUR


def test_an_owners_edit_that_removes_a_feature_drops_its_security_criterion(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    _edit_issue(github)
    agent_runs.model.answers["amend.md"] = "drop 2: the issue removed the limit"

    assert cli.main(["apply", str(four)]) == 0

    text = four.read_text(encoding="utf-8")
    assert "It has a limit" not in acceptance_criteria(text)
    assert (
        "- Waived since the owner's edit to the issue removed the feature it "
        "covers: It has a limit Reason: the issue removed the limit"
    ) in text


def test_a_failed_criterion_the_amendment_kept_asks_for_a_new_plan(
    four: StoredPlan, agent_runs: FakeAgentRuns, github: FakeGitHub
) -> None:
    configure("[apply]\nmax_rounds = 6\n")

    def limit_unmet(tools: dict[str, BaseTool]) -> str:
        for criterion in [*CRITERIA, SECURITY_CRITERION]:
            tools["record_criterion"].invoke(
                {
                    "criterion": criterion,
                    "met": criterion != "It has a limit",
                    "evidence": "checked",
                }
            )
        return "Reviewed."

    github.comments = [_comment()]
    agent_runs.model.answers["amend.md"] = "refuse 2: the limit stops abuse"
    agent_runs.script = [
        step
        for value in range(3)
        for step in (writes("feature.py", f"VALUE = {value}\n"), limit_unmet)
    ]

    assert cli.main(["apply", str(four)]) == 1

    log = read_log(four)
    assert log["criteria_conflicts"] == ["It has a limit"]
    failure = log["runs"][-1]["failure"]
    assert "The plan disagrees with the issue" in failure
    assert "/wonka plan" in failure
    assert "still unmet" not in failure

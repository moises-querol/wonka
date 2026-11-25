from __future__ import annotations

from wonka.apply.coderabbit import expand_scenario_links, fix_prompts
from wonka.git import Comment

RUN = "https://app.coderabbit.ai/change-stack/acme/app/pull/7/verify?cs_source=qa_pr_comment"
ALERTS = f"{RUN}&qaRunId=r1&qaView=history&scenario=alert-eligibility"
SCHEMA = f"{RUN}&qaRunId=r1&qaView=history&scenario=schema-round-trip"


def fix_prompt(title: str, link: str, finding: str) -> str:
    return (
        f"<details>\n<summary>🤖 Fix prompt · {title}</summary>\n<dl>\n<dd>\n<br>\n\n"
        "```text\nFix the bugs reported by CodeRabbit Verify in the linked scenario.\n"
        f"Scenario and evidence:\n{link}\n\n# {finding}\n```\n\n"
        "</dd>\n</dl>\n</details>"
    )


def verify(
    body: str, updated_at: str = "t1", author: str = "coderabbitai[bot]"
) -> Comment:
    return Comment(
        9,
        "conversation",
        author,
        "NONE",
        "<!-- coderabbit-qa-agent -->\n<!-- coderabbit-qa-agent-state run=r1 -->\n"
        "### CodeRabbit Verify\n\n"
        f"| Bugs | [Alerts]({ALERTS.replace('&', '&amp;')}) | Summary |\n"
        f"| Passed | [Schema]({SCHEMA.replace('&', '&amp;')}) | Summary |\n\n"
        f"{body}",
        updated_at,
        bot=True,
    )


def person(body: str) -> Comment:
    return Comment(1, "conversation", "ana", "OWNER", body, "t2")


def test_a_failing_scenario_maps_to_its_fix_prompt() -> None:
    prompts = fix_prompts([verify(fix_prompt("Alerts", ALERTS, "Sender skips rows"))])

    assert list(prompts) == ["alert-eligibility"]
    prompt = prompts["alert-eligibility"]
    assert prompt.author == "coderabbitai[bot]"
    assert prompt.body.startswith(
        "CodeRabbit Verify's fix prompt for the scenario `alert-eligibility`"
    )
    assert "\n\nFix the bugs reported" in prompt.body
    assert prompt.body.endswith("# Sender skips rows")
    assert "CodeRabbit Verify\n" not in prompt.body


def test_the_newest_verify_run_wins() -> None:
    old = verify(fix_prompt("Alerts", ALERTS, "Old finding"), "2026-11-24T00:00:00Z")
    new = verify(fix_prompt("Alerts", ALERTS, "New finding"), "2026-11-25T00:00:00Z")

    assert fix_prompts([new, old])["alert-eligibility"].body.endswith("# New finding")


def test_only_coderabbits_own_verify_comments_count() -> None:
    body = fix_prompt("Alerts", ALERTS, "Finding")
    impostor = verify(body, author="mallory[bot]")
    unflagged = Comment(
        9, "conversation", "coderabbitai[bot]", "NONE", verify(body).body, "t1"
    )

    assert fix_prompts([impostor, unflagged]) == {}


def test_a_persons_link_is_expanded_with_the_fix_prompt() -> None:
    comment = person(f'@wonka-app could you review the "[Alerts]({ALERTS})" issue?')
    every = [verify(fix_prompt("Alerts", ALERTS, "Sender skips rows")), comment]

    [expanded] = expand_scenario_links([comment], every)

    assert expanded.body == comment.body
    assert (expanded.id, expanded.updated_at) == (comment.id, comment.updated_at)
    [quoted] = expanded.quoted
    assert quoted.author == "coderabbitai[bot]"
    assert quoted.body.endswith("# Sender skips rows")


def test_links_without_a_fix_prompt_and_bot_comments_stay_as_they_are() -> None:
    passed = person(f"Is [Schema]({SCHEMA}) right?")
    unknown = person(f"See {RUN}&scenario=missing")
    plain = person("Please rename it.")
    report = verify(fix_prompt("Alerts", ALERTS, "Finding"))

    found = [passed, unknown, plain, report]

    assert expand_scenario_links(found, found) == found

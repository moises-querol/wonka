from __future__ import annotations

from helpers import configure

from wonka.git import Check
from wonka.judged_checks import JudgedChecks, judged_checks

VERCEL = Check(1, "Vercel Preview", "completed", "failure")
DEPENDABOT = Check(2, ".github/dependabot.yml", "queued", None)
BUILD = Check(3, "ci/build", "completed", "success")
TEST = Check(4, "ci/test", "completed", "success")


def test_without_required_checks_those_not_skipped_count() -> None:
    configure('[github]\nskip_checks = ["Vercel*"]\n')

    assert judged_checks([VERCEL, DEPENDABOT, BUILD]) == JudgedChecks(
        (DEPENDABOT, BUILD)
    )


def test_the_default_skips_only_the_dependabot_check() -> None:
    assert judged_checks([VERCEL, DEPENDABOT]).checks == (VERCEL,)


def test_an_empty_skip_list_skips_nothing() -> None:
    configure("[github]\nskip_checks = []\n")

    assert judged_checks([DEPENDABOT]).checks == (DEPENDABOT,)


def test_required_checks_count_alone_whatever_is_skipped() -> None:
    configure('[github]\nskip_checks = ["ci/*"]\nrequired_checks = ["ci/*"]\n')

    judged = judged_checks([VERCEL, BUILD, TEST])

    assert judged == JudgedChecks((BUILD, TEST))
    assert judged.passed


def test_a_required_name_matches_whole_names_in_their_case() -> None:
    configure('[github]\nrequired_checks = ["build", "CI/*", "ci/test"]\n')

    judged = judged_checks([BUILD, TEST])

    assert judged == JudgedChecks((TEST,), ("build", "CI/*"))
    assert not judged.passed
    assert judged.failed == []
    assert judged.pending == []


def test_no_checks_at_all_leave_every_required_name_missing() -> None:
    configure('[github]\nrequired_checks = ["ci/*"]\n')

    assert not judged_checks([]).passed
    assert judged_checks([]).missing == ("ci/*",)

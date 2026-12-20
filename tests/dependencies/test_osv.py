"""OSV's reports on packages, with its HTTP answers faked."""

from __future__ import annotations

import json
from collections.abc import Sequence
from threading import Lock
from typing import Any

import httpx2
import pytest

from wonka.dependencies import osv, web
from wonka.dependencies.osv import OsvError, Report, known_reports
from wonka.lockfiles.model import Package
from wonka.toolchain import GO, NODE, PYTHON, RUST

LODASH = Package(NODE, "lodash", "4.17.0")
DJANGO = Package(PYTHON, "django", "3.2")
CRITICAL = "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H"
LOW = "CVSS:3.1/AV:N/AC:H/PR:N/UI:R/S:U/C:L/I:N/A:N"


class FakeOsv:
    """OSV with the given report IDs by package name, and records by ID.

    `answers` are sent first, one per request, whatever it asks.
    """

    def __init__(
        self,
        found: dict[str, list[str]] | None = None,
        records: dict[str, dict[str, Any]] | None = None,
        answers: Sequence[httpx2.Response | Exception] = (),
    ) -> None:
        self.found = found or {}
        self.records = records or {}
        self.answers = list(answers)
        self.requests: list[httpx2.Request] = []
        self._lock = Lock()

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        with self._lock:
            self.requests.append(request)
            answer = self.answers.pop(0) if self.answers else None
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return answer
        if request.url.path == "/v1/querybatch":
            names = [query["package"]["name"] for query in queries(request)]
            return batch(*(page(*self.found.get(name, ())) for name in names))
        report_id = request.url.path.removeprefix("/v1/vulns/")
        if report_id not in self.records:
            return httpx2.Response(404)
        return httpx2.Response(200, json={"id": report_id, **self.records[report_id]})

    def reports(self, *packages: Package) -> list[Report]:
        return known_reports(packages, httpx2.MockTransport(self))

    @property
    def batches(self) -> list[list[dict[str, Any]]]:
        return [queries(sent) for sent in self.requests if sent.method == "POST"]


def queries(request: httpx2.Request) -> list[dict[str, Any]]:
    return json.loads(request.content)["queries"]


def page(*ids: str, token: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if ids:
        result["vulns"] = [{"id": name, "modified": "2026-01-01"} for name in ids]
    if token is not None:
        result["next_page_token"] = token
    return result


def batch(*results: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(200, json={"results": list(results)})


def one_report(**records: dict[str, Any]) -> Report:
    """Return the one report lodash has when OSV holds these records."""
    named = {name.replace("_", "-"): record for name, record in records.items()}
    (report,) = FakeOsv({"lodash": list(named)}, named).reports(LODASH)
    return report


def rated(severity: str) -> dict[str, Any]:
    return {"database_specific": {"severity": severity}}


def scored(*vectors: str, kind: str = "CVSS_V3") -> dict[str, Any]:
    return {"severity": [{"type": kind, "score": vector} for vector in vectors]}


def test_only_the_ecosystem_name_and_version_are_sent() -> None:
    fake = FakeOsv()

    assert not fake.reports(
        Package(NODE, "lodash", "4.17.0", "https://token@a.example", frozenset("h")),
        Package(PYTHON, "django", "3.2"),
        Package(GO, "golang.org/x/crypto", "v0.10.0"),
        Package(RUST, "time", "0.1"),
    )

    (sent,) = fake.requests
    assert str(sent.url) == "https://api.osv.dev/v1/querybatch"
    assert json.loads(sent.content) == {
        "queries": [
            {"package": {"ecosystem": "npm", "name": "lodash"}, "version": "4.17.0"},
            {"package": {"ecosystem": "PyPI", "name": "django"}, "version": "3.2"},
            {
                "package": {"ecosystem": "Go", "name": "golang.org/x/crypto"},
                "version": "v0.10.0",
            },
            {
                "package": {"ecosystem": "crates.io", "name": "time"},
                "version": "0.1",
            },
        ]
    }


def test_no_packages_need_no_request() -> None:
    fake = FakeOsv()

    assert fake.reports() == []
    assert fake.requests == []


def test_a_package_from_two_sources_is_asked_for_once() -> None:
    fake = FakeOsv()

    fake.reports(LODASH, Package(NODE, "lodash", "4.17.0", "git"))

    assert [len(sent) for sent in fake.batches] == [1]


@pytest.mark.parametrize(
    ("count", "sizes"), [(1000, [1000]), (1001, [1000, 1]), (2500, [1000, 1000, 500])]
)
def test_requests_hold_at_most_1000_packages(count: int, sizes: list[int]) -> None:
    last = f"p{count - 1}"
    fake = FakeOsv({"p0": ["GHSA-a"], last: ["GHSA-b"]}, {"GHSA-a": {}, "GHSA-b": {}})

    reports = fake.reports(*(Package(NODE, f"p{i}", "1.0.0") for i in range(count)))

    assert [len(sent) for sent in fake.batches] == sizes
    assert [(report.package.name, report.id) for report in reports] == [
        ("p0", "GHSA-a"),
        (last, "GHSA-b"),
    ]


def test_every_page_is_followed_even_after_an_empty_one() -> None:
    fake = FakeOsv(
        records={"GHSA-a": {}, "GHSA-b": {}, "GHSA-c": {}},
        answers=[
            batch(page("GHSA-a"), page(token="one")),
            batch(page("GHSA-b", token="two")),
            batch(page("GHSA-c", token="")),
        ],
    )

    reports = fake.reports(LODASH, DJANGO)

    assert [(report.package.name, report.id) for report in reports] == [
        ("lodash", "GHSA-a"),
        ("django", "GHSA-b"),
        ("django", "GHSA-c"),
    ]
    django = {"package": {"ecosystem": "PyPI", "name": "django"}, "version": "3.2"}
    assert fake.batches[1:] == [
        [django | {"page_token": "one"}],
        [django | {"page_token": "two"}],
    ]


def test_pages_without_end_are_an_error() -> None:
    endless = [batch(page(token="again")) for _ in range(osv._MAX_PAGES + 1)]

    with pytest.raises(OsvError, match="did not end"):
        FakeOsv(answers=endless).reports(LODASH)


@pytest.mark.parametrize(
    "failure",
    [
        httpx2.Response(429),
        httpx2.Response(500),
        httpx2.Response(503),
        httpx2.ConnectError("no"),
        httpx2.ReadTimeout("slow"),
    ],
)
def test_a_passing_failure_is_retried(failure: httpx2.Response | Exception) -> None:
    fake = FakeOsv({"lodash": ["GHSA-a"]}, {"GHSA-a": {}}, [failure] * 3)

    assert [report.id for report in fake.reports(LODASH)] == ["GHSA-a"]
    assert len(fake.batches) == 4


def test_waits_between_retries_grow(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(web, "sleep", waits.append)

    with pytest.raises(OsvError, match="it answered 503"):
        FakeOsv(answers=[httpx2.Response(503)] * 4).reports(LODASH)

    assert len(waits) == 3
    assert 0 < waits[0] < waits[2]


def test_it_gives_up_when_osv_stays_unreachable() -> None:
    fake = FakeOsv(answers=[httpx2.ConnectError("secret detail")] * 9)

    with pytest.raises(OsvError, match="could not be reached") as raised:
        fake.reports(LODASH)

    assert len(fake.requests) == 4
    assert "secret detail" not in str(raised.value)


@pytest.mark.parametrize("status", [301, 302, 400, 404])
def test_a_refusal_or_redirect_fails_at_once(status: int) -> None:
    answer = httpx2.Response(
        status, headers={"location": "https://evil.example/"}, text="<b>text</b>"
    )
    fake = FakeOsv(answers=[answer])

    with pytest.raises(OsvError, match=f"it answered {status}") as raised:
        fake.reports(LODASH)

    assert len(fake.requests) == 1
    assert "text" not in str(raised.value)


@pytest.mark.parametrize(
    "body",
    [
        "",
        "not json",
        "[]",
        "{}",
        '{"results": {}}',
        '{"results": []}',
        '{"results": [{}, {}]}',
        '{"results": [null]}',
        '{"results": [{"vulns": "GHSA-a"}]}',
        '{"results": [{"vulns": ["GHSA-a"]}]}',
        '{"results": [{"vulns": [{}]}]}',
        '{"results": [{"vulns": [{"id": "../../secrets"}]}]}',
        '{"results": [{"vulns": [{"id": "GHSA-a?x=1"}]}]}',
        '{"results": [{"vulns": [{"id": "GHSA-a\\n"}]}]}',
        '{"results": [{"next_page_token": 3}]}',
        "[" * 100_000,
    ],
)
def test_an_incomplete_or_malformed_result_is_an_error(body: str) -> None:
    fake = FakeOsv(answers=[httpx2.Response(200, text=body)])

    with pytest.raises(OsvError, match="cannot be read"):
        fake.reports(LODASH)

    assert len(fake.requests) == 1


def test_a_report_that_cannot_be_fetched_is_an_error() -> None:
    fake = FakeOsv({"lodash": ["GHSA-a", "GHSA-b"]}, {"GHSA-a": {}})

    with pytest.raises(OsvError, match="it answered 404 on /vulns/GHSA-b"):
        fake.reports(LODASH)


@pytest.mark.parametrize(
    "record",
    [
        {"id": "GHSA-other"},
        {"aliases": "MAL-1"},
        {"aliases": [1]},
        {"database_specific": "MALWARE"},
        {"database_specific": {"cwe_ids": "CWE-506"}},
        {"severity": ["CVSS_V3"]},
        {"affected": {}},
    ],
)
def test_a_malformed_report_is_an_error(record: dict[str, Any]) -> None:
    with pytest.raises(OsvError, match="cannot be read"):
        one_report(GHSA_a=record)


def test_an_answer_over_the_size_limit_is_an_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(web, "MAX_BYTES", 10)

    with pytest.raises(OsvError, match="too large"):
        FakeOsv().reports(LODASH)


def test_the_whole_check_has_a_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter([0, 0, 0, web.MAX_SECONDS + 1])
    monkeypatch.setattr(web, "monotonic", lambda: next(clock))
    fake = FakeOsv({"lodash": ["GHSA-a"]}, {"GHSA-a": {}})

    with pytest.raises(OsvError, match="seconds"):
        fake.reports(LODASH)


@pytest.mark.parametrize(
    "package",
    [
        Package("custom", "thing", "1"),
        Package(NODE, "thing", ""),
        Package(NODE, "", "1"),
    ],
)
def test_a_package_osv_cannot_look_up_is_an_error(package: Package) -> None:
    fake = FakeOsv()

    with pytest.raises(OsvError, match="OSV cannot check"):
        fake.reports(LODASH, package)

    assert fake.requests == []


def test_a_withdrawn_report_no_longer_counts() -> None:
    fake = FakeOsv(
        {"lodash": ["GHSA-a", "GHSA-b"]},
        {"GHSA-a": {"withdrawn": "2026-01-01T00:00:00Z"}, "GHSA-b": {}},
    )

    assert [report.id for report in fake.reports(LODASH)] == ["GHSA-b"]


@pytest.mark.parametrize(
    ("report_id", "record"),
    [
        ("MAL-2026-1", {}),
        ("GHSA-a", {"aliases": ["CVE-1", "MAL-2026-1"]}),
        ("GHSA-a", {"aliases": ["MAL-2026 <1>"]}),
        ("GHSA-a", {"database_specific": {"cwe_ids": ["CWE-20", "CWE-506"]}}),
    ],
)
def test_malware_is_known_by_its_id_an_alias_or_its_cwe(
    report_id: str, record: dict[str, Any]
) -> None:
    (report,) = FakeOsv({"lodash": [report_id]}, {report_id: record}).reports(LODASH)

    assert report.malware


def test_other_reports_are_not_malware() -> None:
    record = {"aliases": ["CVE-1"], "database_specific": {"cwe_ids": ["CWE-20"]}}

    assert not one_report(GHSA_a=record).malware


@pytest.mark.parametrize(
    ("record", "severity"),
    [
        (rated("LOW"), "low"),
        (rated("MODERATE"), "moderate"),
        (rated("HIGH"), "high"),
        (rated("CRITICAL"), "critical"),
        (rated("LOW") | scored(CRITICAL), "low"),
        (rated("odd") | scored(CRITICAL), "critical"),
        (scored(LOW), "low"),
        (scored(LOW, CRITICAL), "critical"),
        ({"affected": [scored(LOW), scored(CRITICAL)]}, "critical"),
        (scored(LOW, "CVSS:3.1/broken"), None),
        (scored(CRITICAL, kind="CVSS_V4"), None),
        (scored("AV:N/AC:L/Au:N/C:P/I:P/A:P", kind="CVSS_V2"), None),
        ({}, None),
        ({"database_specific": None, "severity": None}, None),
    ],
)
def test_severity_is_the_databases_or_else_the_highest_cvss_v3_score(
    record: dict[str, Any], severity: str | None
) -> None:
    assert one_report(GHSA_a=record).severity == severity


@pytest.mark.parametrize(
    ("score", "severity"),
    [
        (0.0, "low"),
        (3.9, "low"),
        (4.0, "moderate"),
        (6.9, "moderate"),
        (7.0, "high"),
        (8.9, "high"),
        (9.0, "critical"),
    ],
)
def test_scores_are_rated_by_the_bounds_of_cvss_v3(
    score: float, severity: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(osv, "base_score", lambda vector: score)

    assert one_report(GHSA_a=scored(LOW)).severity == severity


def test_an_alias_gives_the_severity_whichever_side_names_the_other() -> None:
    for named, naming in (("GHSA_a", "GO_1"), ("GO_1", "GHSA_a")):
        records: dict[str, dict[str, Any]] = {"GHSA_a": rated("LOW"), "GO_1": {}}
        records[naming] |= {"aliases": [named.replace("_", "-")]}

        report = one_report(**records)

        assert (report.id, report.aliases) == ("GHSA-a", {"GO-1"})
        assert report.severity == "low"


def test_reports_that_share_an_alias_are_one_under_all_their_ids() -> None:
    report = one_report(
        GHSA_a={"aliases": ["CVE-1"]},
        GO_1={"aliases": ["CVE-2"]},
        MAL_1={"aliases": ["CVE-1", "CVE-2", "not an ID"]},
    )

    assert report.id == "MAL-1"
    assert report.ids == {"MAL-1", "GHSA-a", "GO-1", "CVE-1", "CVE-2"}
    assert report.malware


def test_unrelated_reports_stay_apart() -> None:
    records = {"GHSA-a": rated("LOW"), "GHSA-b": rated("HIGH")}

    reports = FakeOsv({"lodash": list(records)}, records).reports(LODASH)

    assert [(report.id, report.severity) for report in reports] == [
        ("GHSA-a", "low"),
        ("GHSA-b", "high"),
    ]


def test_a_report_on_two_packages_is_fetched_once_and_given_for_each() -> None:
    fake = FakeOsv({"lodash": ["GHSA-a"], "django": ["GHSA-a"]}, {"GHSA-a": {}})

    reports = fake.reports(LODASH, DJANGO)

    assert [report.package.name for report in reports] == ["lodash", "django"]
    assert len(fake.requests) == 2

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from helpers import configure, not_stuck, write_profiles

from wonka import repository_config, settings
from wonka.config import Config, RepositoryFile
from wonka.repository_config import RepositoryFileError, parse_file
from wonka.repository_schema import PUBLISHED, URL, json_schema, text

PROFILES = """\
[opus-high]
provider = "openai"
model = "gpt-5-high"

[sonnet-medium]
provider = "openai"
model = "gpt-5-medium"
"""
DOCS = Path(__file__).resolve().parents[1] / "docs"


@pytest.fixture
def operator() -> Config:
    write_profiles(PROFILES)
    configure('[toolchains]\nallowed_images = ["ghcr.io/acme/*"]\n')
    return settings.config()


def parse(text: str, config: Config) -> RepositoryFile:
    return parse_file(".wonka.yaml", "abc123", text, config)


def problems(text: str, config: Config) -> tuple[str, ...]:
    with pytest.raises(RepositoryFileError) as raised:
        parse(text, config)
    assert all(
        line.startswith(".wonka.yaml: ") for line in str(raised.value).split("\n")
    )
    return raised.value.problems


def test_every_key_of_the_file_is_read(operator: Config) -> None:
    file = parse(
        """\
version: 1
pull_requests:
  draft: always
  squash: false
  branch_update: merge
  base_branch: develop
  resolve_threads: never
merging:
  auto_merge: S
  skip_checks: ["Vercel*", "lint"]
roles:
  implement: opus-high
  review: sonnet-medium
toolchains:
  go:
    image: ghcr.io/acme/go-build:{version}
""",
        operator,
    )

    assert file == RepositoryFile(
        name=".wonka.yaml",
        blob="abc123",
        draft="always",
        squash=False,
        branch_update="merge",
        base_branch="develop",
        resolve_threads="never",
        auto_merge="S",
        skip_checks=("Vercel*", "lint"),
        roles={"implement": "opus-high", "review": "sonnet-medium"},
        images={"go": "ghcr.io/acme/go-build:{version}"},
    )


def test_a_file_with_only_its_version_sets_nothing(operator: Config) -> None:
    assert parse("version: 1\n", operator) == RepositoryFile(".wonka.yaml", "abc123")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("pull_requests: {}\n", "version: is required; set it to 1"),
        ("version: 2\n", "version: must be 1, not 2"),
        ("version: true\n", "version: must be 1, not True"),
        ("version: 1.0\n", "version: must be 1, not 1.0"),
        ("version: '1'\n", "version: must be 1, not '1'"),
        ("", "(top level): must be a mapping that starts with version: 1"),
        ("- version\n", "(top level): must be a mapping"),
    ],
)
def test_version_1_is_required(operator: Config, text: str, expected: str) -> None:
    assert any(expected in problem for problem in problems(text, operator))


def test_invalid_yaml_is_an_error_naming_the_file(operator: Config) -> None:
    (problem,) = problems("version: [1\n", operator)

    assert problem.startswith("is not valid YAML")


@pytest.mark.parametrize(
    ("text", "kind", "line"),
    [
        ("version: &one 1\n", "an anchor", 1),
        ("version: 1\nroles: &r {}\n", "an anchor", 2),
        ("version: 1\nroles:\n  - &r x\n", "an anchor", 3),
        ("version: 1\n&k roles: {}\n", "an anchor", 2),
        ("version: 1\nroles: *missing\n", "an alias", 2),
    ],
)
def test_an_anchor_or_an_alias_is_refused_with_its_line(
    operator: Config, text: str, kind: str, line: int
) -> None:
    (problem,) = problems(text, operator)

    assert problem.startswith(f"line {line} has {kind}, which Wonka does not allow")


def test_nested_aliases_are_refused_before_they_expand(operator: Config) -> None:
    levels = ["a0: &a0 [x, x, x, x, x, x, x, x, x, x]"]
    for level in range(1, 6):
        items = ", ".join([f"*a{level - 1}"] * 10)
        levels.append(f"a{level}: &a{level} [{items}]")
    text = "\n".join([*levels, "version: *a5", ""])

    (problem,) = problems(text, operator)

    assert problem.startswith("line 1 has an anchor")


def _bounded(text: str, config: Config) -> tuple[str, ...]:
    """Return the file's problems, once their message is known to be bounded."""
    assert len(text) <= repository_config.MAX_BYTES
    with not_stuck(), pytest.raises(RepositoryFileError) as raised:
        parse(text, config)
    assert len(str(raised.value)) <= repository_config.MAX_MESSAGE_CHARS
    return raised.value.problems


LONG = "x" * 60_000


@pytest.mark.parametrize(
    ("text", "start"),
    [
        (f"version: {LONG}\n", "version: must be 1, not 'xxx"),
        (f"version: [[{LONG}]]\n", "version: must be 1, not [['xxx"),
        (f"version: [{'x, ' * 20_000}]\n", "version: must be 1, not ['x', 'x'"),
        (f"version: {{k: {{? {LONG} : 1}}}}\n", "version: must be 1, not {'k': {'xx"),
        (f"version: 1\n? {LONG}\n: 1\n", "xxx"),
        (f"version: 1\nroles:\n  ? {LONG}\n  : 1\n", "roles.xxx"),
        (f"version: 1\ntoolchains:\n  ? {LONG}\n  : 1\n", "toolchains.xxx"),
        (
            f"version: 1\npull_requests:\n  base_branch: -{LONG}\n",
            "pull_requests.base_branch: '-xxx",
        ),
        (f"version: 1\npull_requests:\n  draft: {LONG}\n", "pull_requests.draft: "),
        (f"version: 1\nroles:\n  implement: {LONG}\n", "roles.implement: profile "),
        (
            f"version: 1\ntoolchains:\n  go:\n    image: {LONG}\n",
            "toolchains.go.image: image 'xxx",
        ),
        (f"version: !{LONG} 1\n", "is not valid YAML: could not determine"),
    ],
    ids=lambda value: value[:30],
)
def test_a_huge_value_or_key_is_cut_in_the_message(
    operator: Config, text: str, start: str
) -> None:
    (problem,) = _bounded(text, operator)

    assert problem.startswith(start)
    assert "..." in problem


def test_a_long_ordinary_value_is_shown_whole(operator: Config) -> None:
    branch = "-" + "b" * 100

    (problem,) = problems(
        f"version: 1\npull_requests:\n  base_branch: {branch}\n", operator
    )

    assert problem == (
        f"pull_requests.base_branch: {branch!r} is not a valid value here"
    )


def test_the_problems_past_the_limit_are_only_counted(operator: Config) -> None:
    limit = repository_config.MAX_PROBLEMS
    keys = [f"k{number}: 1" for number in range(5000)]

    exact = _bounded("\n".join(["version: 1", *keys[:limit]]), operator)
    more = _bounded("\n".join(["version: 1", *keys]), operator)

    assert len(exact) == limit
    assert exact[-1].startswith(f"k{limit - 1}: ")
    assert more == (*exact, f"and {5000 - limit} more")


@pytest.mark.parametrize(
    "value",
    [
        "9" * 5000,
        "2026-13-45",
        ":".join(["1"] * 1000) + ".5",
        "!!int ''",
        "!!bool maybe",
        "!!timestamp now",
    ],
    ids=lambda value: value[:20],
)
def test_a_value_yaml_cannot_build_is_a_problem_of_the_file(
    operator: Config, value: str
) -> None:
    (problem,) = _bounded(f"version: {value}\n", operator)

    assert problem.startswith("is not valid YAML: ")


@pytest.mark.parametrize(
    ("text", "start"),
    [
        ("version: {}\n", "version: must be 1, not "),
        ("version: [{}]\n", "version: must be 1, not ["),
        ("version: 1\n? {}\n: 1\n", "an integer"),
        ("version: 1\nroles:\n  ? {}\n  : 1\n", "roles.an integer"),
        ("version: 1\npull_requests:\n  draft: {}\n", "pull_requests.draft: must be"),
    ],
)
def test_an_integer_too_long_to_print_is_a_problem_of_the_file(
    operator: Config, text: str, start: str
) -> None:
    (problem,) = _bounded(text.replace("{}", "0x" + "f" * 5000), operator)

    assert problem.startswith(start)
    assert "an integer of 20000 bits" in problem


@pytest.mark.parametrize(
    ("text", "path"),
    [
        ("budget:\n  max_tokens_per_repository_per_day: 10\n", "budget"),
        ("apply:\n  max_rounds: 50\n", "apply"),
        ("pull_requests:\n  max_open_pull_requests: 50\n", "pull_requests.max_open"),
        ("pull_requests:\n  label: other\n", "pull_requests.label"),
        ("pull_requests:\n  branch_prefix: x/\n", "pull_requests.branch_prefix"),
        ("merging:\n  max_bot_runs: 9\n", "merging.max_bot_runs"),
        ("merging:\n  trusted_logins: [me]\n", "merging.trusted_logins"),
        ("trusted_associations: [NONE]\n", "trusted_associations"),
        ("work_filed_bugs: true\n", "work_filed_bugs"),
        ("max_agent_steps:\n  implement: 999\n", "max_agent_steps"),
        ("paths:\n  workspace: /\n", "paths"),
        ("github:\n  app_id: 1\n", "github"),
        ("toolchains:\n  allowed_images: ['*']\n", "toolchains.allowed_images"),
        ("toolchains:\n  go:\n    default_version: '9'\n", "toolchains.go.default"),
        ("toolchains:\n  go:\n    install: curl evil\n", "toolchains.go.install"),
        ("toolchains:\n  go:\n    test: 'true'\n", "toolchains.go.test"),
        ("roles:\n  default: opus-high\n", "roles.default"),
        ("dependencies:\n  new_packages: ask\n", "dependencies"),
        ("new_packages: ask\n", "new_packages"),
        ("merging:\n  min_age_days: 0\n", "merging.min_age_days"),
        ("merging:\n  refuse_severity: critical\n", "merging.refuse_severity"),
    ],
)
def test_operator_only_keys_are_errors(operator: Config, text: str, path: str) -> None:
    (problem,) = problems(f"version: 1\n{text}", operator)

    assert problem.startswith(path)
    assert "is the operator's to set" in problem


def test_an_unknown_key_names_its_path_and_the_keys_there(operator: Config) -> None:
    (problem,) = problems("version: 1\npull_requests:\n  drafts: never\n", operator)

    assert problem == (
        "pull_requests.drafts: is not a key here; use one of draft, squash, "
        "branch_update, base_branch, resolve_threads"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("pull_requests:\n  draft: sometimes\n", "pull_requests.draft: must be one of"),
        ("pull_requests:\n  squash: 'yes'\n", "pull_requests.squash: must be true or"),
        ("pull_requests:\n  branch_update: squash\n", "pull_requests.branch_update:"),
        ("pull_requests:\n  resolve_threads: all\n", "pull_requests.resolve_threads:"),
        ("pull_requests:\n  base_branch: ''\n", "pull_requests.base_branch: must be"),
        ("pull_requests:\n  base_branch: --force\n", "pull_requests.base_branch:"),
        ("pull_requests:\n  base_branch: a..b\n", "pull_requests.base_branch:"),
        ("pull_requests: draft\n", "pull_requests: must be a mapping"),
        ("merging:\n  auto_merge: L\n", "merging.auto_merge: must be one of never"),
        ("merging:\n  skip_checks: lint\n", "merging.skip_checks: must be a list"),
        ("merging:\n  skip_checks: ['']\n", "merging.skip_checks: must be a list"),
        ("roles:\n  implement: 3\n", "roles.implement: must be a non-empty string"),
        ("roles:\n  writer: opus-high\n", "roles.writer: is not a key here"),
        ("toolchains:\n  cobol:\n    image: ghcr.io/acme/c\n", "toolchains.cobol:"),
        ("toolchains:\n  go:\n    image: '-x'\n", "toolchains.go.image: '-x' is not"),
    ],
)
def test_wrong_types_and_values_name_the_key(
    operator: Config, text: str, expected: str
) -> None:
    (problem,) = problems(f"version: 1\n{text}", operator)

    assert problem.startswith(expected)


def test_every_problem_is_reported_and_nothing_applies(operator: Config) -> None:
    found = problems(
        "version: 1\npull_requests:\n  draft: never\n  squash: maybe\n"
        "merging:\n  auto_merge: huge\n",
        operator,
    )

    assert [problem.split(":")[0] for problem in found] == [
        "pull_requests.squash",
        "merging.auto_merge",
    ]


def test_yolo_is_the_operators_alone(operator: Config) -> None:
    (problem,) = problems("version: 1\nmerging:\n  auto_merge: yolo\n", operator)

    assert problem == (
        "merging.auto_merge: yolo is the operator's alone; use one of never, S, M"
    )


def test_a_role_names_only_a_profile_the_operator_defines(operator: Config) -> None:
    (problem,) = problems(
        "version: 1\nroles:\n  implement: anthropic:claude-opus\n", operator
    )

    assert problem == (
        "roles.implement: profile 'anthropic:claude-opus' is not one the "
        "operator's config defines; use one of opus-high, sonnet-medium"
    )


def test_without_profiles_no_role_can_be_picked() -> None:
    (problem,) = problems("version: 1\nroles:\n  review: mine\n", settings.config())

    assert problem.endswith("it defines none")


def test_without_allowed_images_every_image_is_refused() -> None:
    (problem,) = problems(
        "version: 1\ntoolchains:\n  python:\n    image: ghcr.io/acme/py\n",
        settings.config(),
    )

    assert problem == (
        "toolchains.python.image: image 'ghcr.io/acme/py' is refused: the "
        "operator's [toolchains] allowed_images is empty, so the repository may "
        "name no image"
    )


def test_an_image_must_match_an_allowed_pattern_with_its_version_filled(
    operator: Config,
) -> None:
    (problem,) = problems(
        "version: 1\ntoolchains:\n  node:\n    image: docker.io/evil:{version}\n",
        operator,
    )

    assert problem == (
        "toolchains.node.image: image 'docker.io/evil:lts' matches none of the "
        "operator's allowed_images: ghcr.io/acme/*"
    )


def test_the_published_schema_is_up_to_date() -> None:
    published = DOCS / PUBLISHED

    assert published.read_text(encoding="utf-8") == text(), (
        f"Regenerate it: uv run python -m wonka.repository_schema > docs/{PUBLISHED}"
    )


def test_the_schema_has_the_validators_keys_and_values() -> None:
    schema: Any = json_schema()
    properties = schema["properties"]

    assert schema["$id"] == URL
    assert schema["required"] == ["version"]
    assert set(properties) == {
        "version",
        "pull_requests",
        "merging",
        "roles",
        "toolchains",
    }
    merging = properties["merging"]["properties"]
    assert merging["auto_merge"]["enum"] == ["never", "S", "M"]
    assert merging["skip_checks"]["type"] == "array"
    assert set(properties["toolchains"]["properties"]) == {
        "python",
        "go",
        "node",
        "rust",
    }
    assert "default" not in properties["roles"]["properties"]

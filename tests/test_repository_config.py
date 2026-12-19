from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from helpers import configure, write_profiles

from wonka import settings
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
  required_checks: ["ci/circleci: *"]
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
        required_checks=("ci/circleci: *",),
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
        (
            "pull_requests:\n  read_check: true\n",
            "pull_requests.read_check: is not a key",
        ),
        ("pull_requests:\n  branch_update: squash\n", "pull_requests.branch_update:"),
        ("pull_requests:\n  resolve_threads: all\n", "pull_requests.resolve_threads:"),
        ("pull_requests:\n  base_branch: ''\n", "pull_requests.base_branch: must be"),
        ("pull_requests:\n  base_branch: --force\n", "pull_requests.base_branch:"),
        ("pull_requests:\n  base_branch: a..b\n", "pull_requests.base_branch:"),
        ("pull_requests: draft\n", "pull_requests: must be a mapping"),
        ("merging:\n  auto_merge: L\n", "merging.auto_merge: must be one of never"),
        ("merging:\n  skip_checks: lint\n", "merging.skip_checks: must be a list"),
        ("merging:\n  skip_checks: ['']\n", "merging.skip_checks: must be a list"),
        ("merging:\n  required_checks: ci\n", "merging.required_checks: must be a"),
        ("merging:\n  required_checks: ['']\n", "merging.required_checks: must be a"),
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
    assert merging["required_checks"]["type"] == "array"
    assert set(properties["toolchains"]["properties"]) == {
        "python",
        "go",
        "node",
        "rust",
    }
    assert "default" not in properties["roles"]["properties"]

from __future__ import annotations

import pytest

from wonka.git import PullRequestFile
from wonka.profiles import (
    fits_size,
    is_documentation,
    merged_profile,
    modules,
    planned_profile,
)

PLAN = """\
# Generated plan

## Summary
Add a feature.

## Steps
1. Create `src/wonka/work/feature.py`.
2. Change `src/wonka/workspace.py` and `docs/guide.md`.
3. Introduce `tests/test_feature.py`.

## Category
feat, S
"""


def test_the_same_plan_text_always_gives_the_same_profile() -> None:
    profile = planned_profile(PLAN, "hash")

    assert profile == planned_profile(PLAN, "hash")
    assert profile == {
        "plan_sha256": "hash",
        "type": "feat",
        "size": "S",
        "steps": 3,
        "named": [
            "docs/guide.md",
            "src/wonka/work/feature.py",
            "src/wonka/workspace.py",
            "tests/test_feature.py",
        ],
        "created": ["src/wonka/work/feature.py", "tests/test_feature.py"],
        "modules": ["src/wonka/work/"],
        "documentation": True,
    }


@pytest.mark.parametrize("line", [None, "banana, banana2"])
def test_an_unreadable_category_is_left_out_and_the_rest_kept(line: str | None) -> None:
    category = f"## Category\n{line}\n" if line else ""
    plan = (
        f"# Generated plan\n\n## Steps\n1. Create `src/wonka/feature.py`.\n\n{category}"
    )

    profile = planned_profile(plan, "hash")

    assert "type" not in profile
    assert "size" not in profile
    assert profile.get("plan_sha256") == "hash"
    assert profile.get("steps") == 1
    assert profile.get("named") == ["src/wonka/feature.py"]
    assert profile.get("created") == ["src/wonka/feature.py"]


def test_a_file_the_clause_introduces_as_new_is_created() -> None:
    plan = (
        "Create `src/wonka/feature.py`. "
        "Introduce `tests/test_feature.py` and a new file `docs/guide.md`. "
        "Change `src/wonka/workspace.py`, then add the loader to it."
    )

    profile = planned_profile(plan, "")

    assert profile.get("named") == [
        "docs/guide.md",
        "src/wonka/feature.py",
        "src/wonka/workspace.py",
        "tests/test_feature.py",
    ]
    assert profile.get("created") == [
        "docs/guide.md",
        "src/wonka/feature.py",
        "tests/test_feature.py",
    ]


def test_a_new_marker_after_the_name_marks_the_file_created() -> None:
    plan = (
        "Add `src/wonka/profiles.py` (new; modelled on `src/wonka/plan/sections.py`)."
    )

    profile = planned_profile(plan, "")

    assert profile.get("named") == [
        "src/wonka/plan/sections.py",
        "src/wonka/profiles.py",
    ]
    assert profile.get("created") == ["src/wonka/profiles.py"]


def test_a_new_marker_after_a_bold_name_marks_the_file_created() -> None:
    plan = "3. **`src/wonka/profiles.py`** (new; modelled on `sections.py`)."

    assert planned_profile(plan, "").get("created") == ["src/wonka/profiles.py"]


def test_a_bare_name_the_plan_also_names_by_path_is_listed_once() -> None:
    plan = (
        "Update `docs/GUIDE.md` and `src/wonka/profiles.py` (new). "
        "In `GUIDE.md`, describe it; `profiles.py` (new) holds the rules. "
        "Run `test_profile.py`."
    )

    profile = planned_profile(plan, "")

    assert profile.get("named") == [
        "docs/GUIDE.md",
        "src/wonka/profiles.py",
        "test_profile.py",
    ]
    assert profile.get("created") == ["src/wonka/profiles.py"]


@pytest.mark.parametrize(
    "clause",
    ["Add `src/wonka/config.py`.", "Add the loader to `src/wonka/config.py`."],
)
def test_an_existing_file_the_plan_adds_is_not_created(clause: str) -> None:
    profile = planned_profile(clause, "")

    assert profile.get("named") == ["src/wonka/config.py"]
    assert profile.get("created") == []


@pytest.mark.parametrize(
    ("token", "path"),
    [
        ("`feature.py`", True),
        ("`config.example.toml`", True),
        ("`src/wonka/workspace.py`", True),
        ("`pyproject.toml`", True),
        ("`tests/test_profile.py`", True),
        ("`README.md`", True),
        ("`uv.lock`", True),
        ("`Makefile`", True),
        ("`feat`", False),
        ("`S`", False),
        ("`type, size`", False),
        ("`name.ext`", False),
        ("`.md`", False),
        ("`cli.main`", False),
        ("`FakeGitHub.pull_request`", False),
        ("`api.github.com`", False),
        ("`log.json`", False),
        ("`plan.md`", False),
        ("`report.md`", False),
        ("`pulls/<number>/files`", False),
        ("`https://github.com/acme/widgets`", False),
        ("`~/.wonka/workspace`", False),
        ("`src/../secret.py`", False),
    ],
)
def test_only_a_backticked_repository_path_names_a_file(token: str, path: bool) -> None:
    profile = planned_profile(f"Use {token} here.", "")

    assert (profile.get("named") == [token.strip("`")]) is path


def test_modules_are_the_folders_under_the_source_root() -> None:
    assert modules(
        ["src/wonka/workspace.py", "src/wonka/work/command.py", "src/wonka/deep/x.py"]
    ) == ["src/wonka/deep/", "src/wonka/work/"]
    assert modules(["src/one/a.py", "src/two/b.py", "src/top.py"]) == [
        "src/one/",
        "src/two/",
    ]
    assert modules(["tests/test_x.py", "docs/guide.md", "README.md"]) == []
    assert modules([]) == []


def test_documentation_is_a_markdown_file_or_one_under_a_docs_folder() -> None:
    assert is_documentation("README.md")
    assert is_documentation("docs/guide.md")
    assert is_documentation("src/wonka/docs/notes.txt")
    assert not is_documentation("src/wonka/workspace.py")
    assert not is_documentation("mydocs/notes.txt")


def test_merged_profile_takes_paths_and_line_sums_from_the_files() -> None:
    files = [
        PullRequestFile("src/wonka/work/feature.py", "added", 40, 0),
        PullRequestFile("src/wonka/workspace.py", "modified", 3, 1),
        PullRequestFile("docs/guide.md", "removed", 0, 12),
    ]

    assert merged_profile(files) == {
        "changed": [
            "docs/guide.md",
            "src/wonka/work/feature.py",
            "src/wonka/workspace.py",
        ],
        "added": ["src/wonka/work/feature.py"],
        "modules": ["src/wonka/work/"],
        "documentation": True,
        "additions": 43,
        "deletions": 13,
    }


def test_planned_and_merged_profiles_classify_the_same_paths_alike() -> None:
    paths = ["src/wonka/work/feature.py", "src/wonka/workspace.py", "docs/guide.md"]
    plan = " ".join(f"Change `{path}`." for path in paths)

    planned = planned_profile(plan, "")
    merged = merged_profile([PullRequestFile(path, "modified", 1, 0) for path in paths])

    assert planned.get("modules") == merged["modules"] == ["src/wonka/work/"]
    assert planned.get("documentation") is merged["documentation"] is True


@pytest.mark.parametrize(("size", "lines"), [("S", 99), ("M", 300)])
def test_a_size_covers_up_to_its_changed_lines(size: str, lines: int) -> None:
    at_limit = PullRequestFile("app.py", "modified", lines, 0)
    over_limit = PullRequestFile("app.py", "modified", lines + 1, 0)

    assert fits_size(merged_profile([at_limit]), size)
    assert not fits_size(merged_profile([over_limit]), size)


def test_a_change_within_a_sizes_limits_fits_it() -> None:
    profile = merged_profile(
        [
            PullRequestFile("src/wonka/work/feature.py", "added", 40, 0),
            PullRequestFile("src/wonka/feature.py", "modified", 5, 4),
        ]
    )

    assert fits_size(profile, "S")
    assert fits_size(profile, "M")


@pytest.mark.parametrize(
    "files",
    [
        [PullRequestFile("src/wonka/work/feature.py", "added", 60, 40)],
        [
            PullRequestFile("src/wonka/work/one.py", "added", 1, 0),
            PullRequestFile("src/wonka/work/two.py", "added", 1, 0),
            PullRequestFile("src/wonka/work/three.py", "added", 1, 0),
            PullRequestFile("src/wonka/work/four.py", "added", 1, 0),
        ],
        [
            PullRequestFile("src/wonka/work/one.py", "added", 1, 0),
            PullRequestFile("src/wonka/apply/two.py", "added", 1, 0),
        ],
    ],
    ids=["over the changed lines", "over the files", "over the modules"],
)
def test_a_change_over_any_of_a_sizes_limits_does_not_fit(
    files: list[PullRequestFile],
) -> None:
    assert not fits_size(merged_profile(files), "S")


@pytest.mark.parametrize("size", ["L", "XL", ""])
def test_a_size_without_limits_fits_no_change(size: str) -> None:
    assert not fits_size(merged_profile([]), size)

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from helpers import configure, write_profiles

from wonka import settings
from wonka.config import RepositoryFile
from wonka.toolchain import sourced_image

PROFILES = """\
[opus-high]
provider = "openai"
model = "gpt-5-high"

[cheap]
provider = "openai"
model = "gpt-5-mini"
"""


@contextmanager
def repository(**values: object) -> Iterator[None]:
    """Run the block as a step of a repository whose file sets `values`."""
    with settings.repository_scope():
        settings.use_repository(RepositoryFile(".wonka.yaml", "abc", **values))  # type: ignore[arg-type]
        yield


def test_without_a_file_the_operators_settings_apply() -> None:
    configure('[github]\ndraft = "always"\nauto_merge = "M"\n')

    with settings.repository_scope():
        assert settings.draft_mode() == "always"
        assert settings.auto_merge() == "M"
        assert settings.repository_file() is None


def test_the_file_replaces_the_settings_the_repository_owns() -> None:
    configure(
        '[github]\ndraft = "always"\nsquash = true\nbranch_update = "rebase"\n'
        'base_branch = "main"\nresolve_threads = "always"\n'
        'skip_checks = ["Netlify*"]\nrequired_checks = ["ci/*"]\n'
    )

    with repository(
        draft="never",
        squash=False,
        branch_update="merge",
        base_branch="develop",
        resolve_threads="bots",
        skip_checks=("Vercel*",),
        required_checks=("build",),
    ):
        assert settings.draft_mode() == "never"
        assert settings.squash_on_ready() is False
        assert settings.branch_update() == "merge"
        assert settings.base_branch() == "develop"
        assert settings.resolve_threads() == "bots"
        assert settings.skipped_checks() == ("Vercel*",)
        assert settings.required_checks() == ("build",)

    assert settings.draft_mode() == "always"
    assert settings.skipped_checks() == ("Netlify*",)
    assert settings.required_checks() == ("ci/*",)


def test_keys_the_file_leaves_out_keep_the_operators() -> None:
    configure('[github]\ndraft = "always"\nresolve_threads = "always"\n')

    with repository(squash=False):
        assert settings.draft_mode() == "always"
        assert settings.resolve_threads() == "always"
        assert settings.skipped_checks() == (".github/dependabot.yml",)
        assert settings.required_checks() == ()


def test_an_empty_check_list_in_the_file_replaces_the_operators() -> None:
    configure('[github]\nrequired_checks = ["ci/*"]\n')

    with repository(skip_checks=(), required_checks=()):
        assert settings.skipped_checks() == ()
        assert settings.required_checks() == ()


@pytest.mark.parametrize(
    ("operator", "file", "expected"),
    [
        ("never", "M", "never"),
        ("S", "M", "S"),
        ("M", "S", "S"),
        ("M", "never", "never"),
        ("yolo", "M", "M"),
        ("S", "S", "S"),
    ],
)
def test_auto_merge_is_capped_at_the_operators(
    operator: str, file: str, expected: str
) -> None:
    configure(f'[github]\nauto_merge = "{operator}"\n')

    with repository(auto_merge=file):
        assert settings.auto_merge() == expected


def test_work_yolo_overrides_the_file_and_the_config() -> None:
    configure('[github]\nauto_merge = "S"\n')
    token = settings.set_yolo(True)
    try:
        with repository(auto_merge="never"):
            assert settings.auto_merge() == "yolo"
    finally:
        settings.reset_yolo(token)


def test_roles_pick_among_the_operators_profiles() -> None:
    write_profiles(PROFILES)
    configure('[roles]\nimplement = "cheap"\nreview = "cheap"\n')

    with repository(roles={"implement": "opus-high"}):
        models = settings.model_settings()

    assert models["implement"].profile == "opus-high"
    assert models["review"].profile == "cheap"


def test_the_profile_option_outranks_the_roles_of_the_file() -> None:
    write_profiles(PROFILES)
    configure('[roles]\nimplement = "cheap"\n')
    token = settings.set_profile("cheap")
    try:
        with repository(roles={"implement": "opus-high"}):
            models = settings.model_settings()
    finally:
        settings.reset_profile(token)

    assert models["implement"].profile == "cheap"


def test_a_profile_removed_since_validation_keeps_the_operators_role() -> None:
    write_profiles(PROFILES)
    configure('[roles]\nimplement = "cheap"\n')

    with repository(roles={"implement": "gone"}):
        assert settings.model_settings()["implement"].profile == "cheap"


def read_nothing(name: str) -> str | None:
    return None


def read_go_mod(name: str) -> str | None:
    return "module x\n\ngo 1.25.1\n" if name == "go.mod" else None


def test_an_image_follows_the_shipped_then_config_then_section_then_file() -> None:
    assert sourced_image("go", read_go_mod, "acme/widgets") == (
        "docker.io/library/golang:1.25",
        "default",
    )
    configure(
        '[toolchains]\nallowed_images = ["ghcr.io/acme/*"]\n'
        '[toolchains.go]\nimage = "mirror.local/go:{version}"\n'
    )
    assert sourced_image("go", read_go_mod, "acme/widgets") == (
        "mirror.local/go:1.25",
        "config",
    )
    section = "section.local/go:{version}"
    assert sourced_image("go", read_go_mod, "acme/widgets", section) == (
        "section.local/go:1.25",
        "config",
    )
    with repository(images={"go": "ghcr.io/acme/go-build:{version}"}):
        assert sourced_image("go", read_go_mod, "acme/widgets", section) == (
            "ghcr.io/acme/go-build:1.25",
            "repository",
        )
        # A toolchain the file leaves out keeps the operator's image.
        assert sourced_image("node", read_nothing, "acme/widgets")[1] == "default"


def test_the_files_image_is_checked_again_once_the_folder_fills_its_version() -> None:
    configure('[toolchains]\nallowed_images = ["ghcr.io/acme/go:1.24*"]\n')

    with repository(images={"go": "ghcr.io/acme/go:{version}"}):
        assert sourced_image("go", read_go_mod, "acme/widgets") == (
            "docker.io/library/golang:1.25",
            "default",
        )


def test_the_files_image_needs_allowed_images_when_the_step_runs() -> None:
    with repository(images={"python": "ghcr.io/acme/py"}):
        assert sourced_image("python", read_nothing, "acme/widgets") == (
            "ghcr.io/astral-sh/uv:debian",
            "default",
        )


def test_the_scope_restores_the_settings_it_found() -> None:
    with repository(draft="never"):
        with settings.repository_scope():
            assert settings.repository_file() is None
        assert settings.draft_mode() == "never"
    assert settings.repository_file() is None


def test_steps_on_two_repositories_at_once_read_their_own_settings() -> None:
    configure('[github]\nauto_merge = "M"\n')
    started = threading.Barrier(2)
    seen: dict[str, tuple[object, ...]] = {}
    errors: list[BaseException] = []

    def step(name: str, draft: str, auto_merge: str, checks: tuple[str, ...]) -> None:
        try:
            with repository(draft=draft, auto_merge=auto_merge, skip_checks=checks):
                # Both threads have set their file before either reads one.
                started.wait(timeout=5)
                seen[name] = (
                    settings.draft_mode(),
                    settings.auto_merge(),
                    settings.skipped_checks(),
                )
                started.wait(timeout=5)
        except BaseException as error:
            errors.append(error)

    threads = [
        threading.Thread(target=step, args=("widgets", "never", "S", ("lint",))),
        threading.Thread(target=step, args=("gadgets", "always", "M", ("e2e*",))),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert seen == {
        "widgets": ("never", "S", ("lint",)),
        "gadgets": ("always", "M", ("e2e*",)),
    }
    assert settings.repository_file() is None

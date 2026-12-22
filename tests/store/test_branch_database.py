"""In dev mode, Wonka run from a branch's checkout works on a copy of a database
behind it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from revisions import HEAD, NEXT

from wonka import cli
from wonka.settings import workspace_store
from wonka.store import DATABASE, branch, open_store, schema
from wonka.store.sqlite import SQLiteStore

SLUG = "acme/widgets"
BRANCH = "feat/93-pull-request-state"
NOTE_UPGRADE = """
with op.batch_alter_table("baselines") as batch:
    batch.add_column(sa.Column("note", sa.Text()))
"""
NOTE_DOWNGRADE = """
with op.batch_alter_table("baselines") as batch:
    batch.drop_column("note")
"""


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """The configured workspace, as the CLI's commands find it."""
    return tmp_path / "workspace"


@pytest.fixture
def live(workspace: Path) -> Path:
    return workspace / "wonka.db"


@pytest.fixture
def on_branch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[str], None]:
    """Run in dev mode as if from a checkout whose HEAD is `head`, a ref or a
    commit."""

    def check_out(head: str) -> None:
        monkeypatch.setenv(branch.DEV, "1")
        monkeypatch.setattr(branch, "_dev", True)
        root = tmp_path / "checkout"
        (root / ".git").mkdir(parents=True, exist_ok=True)
        (root / ".git" / "HEAD").write_text(f"{head}\n", encoding="utf-8")
        monkeypatch.setattr(branch, "checkout", lambda: root)

    return check_out


@pytest.fixture
def behind(live: Path, add_revision: Callable[..., None]) -> Path:
    """A live database with a baseline at the head, and a branch head after it."""
    SQLiteStore(live).save_baseline(SLUG, "abc123")
    add_revision(NEXT, HEAD, "note baselines", NOTE_UPGRADE, NOTE_DOWNGRADE)
    return live


def test_a_branch_works_on_a_copy_and_leaves_the_live_database(
    behind: Path,
    workspace: Path,
    on_branch: Callable[[str], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    on_branch(f"ref: refs/heads/{BRANCH}")
    copy = workspace / "wonka.db.branch-feat-93-pull-request-state"

    store = open_store(workspace, workspace / DATABASE)

    assert store.baseline(SLUG) == "abc123"
    assert schema.current(behind) == HEAD
    assert schema.current(copy) == NEXT
    assert capsys.readouterr().err == (
        f"wonka: Branch {BRANCH} uses its own database, {copy}, not {behind}; "
        "delete the copy once the branch is done with it.\n"
    )
    assert schema.backups(behind) == []


def test_a_second_command_reuses_the_branchs_copy(
    behind: Path,
    on_branch: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    on_branch(f"ref: refs/heads/{BRANCH}")
    copy = branch.database(behind)
    SQLiteStore(copy).save_baseline(SLUG, "on the branch")

    def copy_again(path: Path, target: Path) -> None:
        raise AssertionError(f"copied {path} to {target} again")

    monkeypatch.setattr(schema, "copy_once", copy_again)

    assert branch.database(behind) == copy
    assert SQLiteStore(copy).baseline(SLUG) == "on the branch"
    assert capsys.readouterr().err.count("\n") == 1


@pytest.mark.parametrize(
    "head", ["ref: refs/heads/main", None], ids=["main", "package install"]
)
def test_main_and_an_installed_package_upgrade_the_live_database(
    behind: Path,
    workspace: Path,
    on_branch: Callable[[str], None],
    head: str | None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if head is not None:
        on_branch(head)

    assert open_store(workspace, workspace / DATABASE).baseline(SLUG) == "abc123"

    assert schema.current(behind) == NEXT
    assert list(behind.parent.glob("*.branch-*")) == []
    assert capsys.readouterr().err == ""


def test_a_branch_at_the_live_databases_revision_uses_it(
    live: Path, workspace: Path, on_branch: Callable[[str], None]
) -> None:
    SQLiteStore(live).save_baseline(SLUG, "abc123")
    on_branch(f"ref: refs/heads/{BRANCH}")

    assert open_store(workspace, workspace / DATABASE).baseline(SLUG) == "abc123"

    assert list(workspace.glob("*.branch-*")) == []


def test_a_detached_head_counts_as_a_branch(
    behind: Path, on_branch: Callable[[str], None]
) -> None:
    on_branch("0123456789abcdef0123456789abcdef01234567")

    assert branch.database(behind) == behind.with_name(
        "wonka.db.branch-detached-0123456789ab"
    )


def test_a_worktree_reads_the_branch_from_its_git_folder(tmp_path: Path) -> None:
    folder = tmp_path / "repo" / ".git" / "worktrees" / "wonka-93"
    folder.mkdir(parents=True)
    (folder / "HEAD").write_text(f"ref: refs/heads/{BRANCH}\n", encoding="utf-8")
    root = tmp_path / "wonka-93"
    root.mkdir()
    (root / ".git").write_text(f"gitdir: {folder}\n", encoding="utf-8")

    assert branch.branch(root) == BRANCH


@pytest.mark.parametrize("value", [None, "0", "False"])
def test_without_dev_mode_a_branch_refuses_to_upgrade_the_live_database(
    behind: Path,
    workspace: Path,
    on_branch: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str | None,
) -> None:
    on_branch(f"ref: refs/heads/{BRANCH}")
    if value is None:
        monkeypatch.delenv(branch.DEV)
    else:
        monkeypatch.setenv(branch.DEV, value)

    assert cli.main(["db", "upgrade"]) == 1

    assert schema.current(behind) == HEAD
    assert schema.backups(behind) == []
    assert list(workspace.glob("*.branch-*")) == []
    assert capsys.readouterr().err == (
        f"wonka: error: branch {BRANCH} reads schema revision {NEXT}, but "
        f"{behind} is at {HEAD}, and upgrading it would stop the Wonka "
        f"installed from main. Set {branch.DEV}=1 to work on a copy of it.\n"
    )


def test_without_dev_mode_a_branch_creates_a_missing_live_database(
    live: Path,
    workspace: Path,
    on_branch: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    on_branch(f"ref: refs/heads/{BRANCH}")
    monkeypatch.delenv(branch.DEV)

    assert cli.main(["db", "upgrade"]) == 0

    assert schema.current(live) == schema.head()
    assert list(workspace.glob("*.branch-*")) == []


def test_db_current_reports_the_branchs_copy(
    behind: Path,
    workspace: Path,
    on_branch: Callable[[str], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    on_branch(f"ref: refs/heads/{BRANCH}")
    copy = workspace / "wonka.db.branch-feat-93-pull-request-state"

    assert cli.main(["db", "current"]) == 0

    output = capsys.readouterr()
    assert output.out.startswith(f"Database: {copy}\nRevision: {HEAD} (older")
    assert str(copy) in output.err
    assert schema.current(behind) == HEAD


def test_db_upgrade_upgrades_the_branchs_copy(
    behind: Path,
    workspace: Path,
    on_branch: Callable[[str], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    on_branch(f"ref: refs/heads/{BRANCH}")
    copy = workspace / "wonka.db.branch-feat-93-pull-request-state"

    assert cli.main(["db", "upgrade"]) == 0

    assert capsys.readouterr().out.startswith(f"Upgraded {copy} from {HEAD} to {NEXT}.")
    assert schema.current(copy) == NEXT
    assert schema.current(behind) == HEAD


def test_db_downgrade_downgrades_the_branchs_copy(
    behind: Path,
    workspace: Path,
    on_branch: Callable[[str], None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    on_branch(f"ref: refs/heads/{BRANCH}")
    copy = workspace / "wonka.db.branch-feat-93-pull-request-state"
    SQLiteStore(branch.database(behind)).baseline(SLUG)

    assert cli.main(["db", "downgrade", HEAD, "--yes"]) == 0

    assert f"Downgraded {copy} to {HEAD}." in capsys.readouterr().out
    assert schema.current(copy) == HEAD
    assert schema.current(behind) == HEAD


@pytest.mark.parametrize("value", ["1", " TRUE "])
def test_dev_mode_takes_1_and_true(value: str) -> None:
    assert branch.dev_mode(value) is True


def test_an_unknown_dev_mode_value_stops_the_command(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(branch.DEV, "yes")

    with pytest.raises(SystemExit) as stopped:
        cli.main(["db", "current"])

    assert stopped.value.code == 2
    assert capsys.readouterr().err == (
        "wonka: error: WONKA_DEV='yes' is neither 1, true, 0, false, nor empty.\n"
    )


@pytest.fixture
def elsewhere(
    tmp_path: Path, config_file: Path, add_revision: Callable[..., None]
) -> Path:
    """A configured database outside the workspace, behind a branch head."""
    database = tmp_path / "data" / "state.db"
    with config_file.open("a", encoding="utf-8") as config:
        config.write(f'database = "{database}"\n')
    SQLiteStore(database).save_baseline(SLUG, "abc123")
    add_revision(NEXT, HEAD, "note baselines", NOTE_UPGRADE, NOTE_DOWNGRADE)
    return database


def test_a_branchs_copy_sits_beside_the_configured_database(
    elsewhere: Path, workspace: Path, on_branch: Callable[[str], None]
) -> None:
    on_branch(f"ref: refs/heads/{BRANCH}")
    copy = elsewhere.with_name("state.db.branch-feat-93-pull-request-state")

    assert workspace_store().baseline(SLUG) == "abc123"

    assert schema.current(copy) == NEXT
    assert (elsewhere.parent / "locks" / copy.name).is_dir()
    assert list(workspace.glob("*.branch-*")) == []


def test_an_upgrade_backs_up_beside_the_configured_database(
    elsewhere: Path, workspace: Path
) -> None:
    assert workspace_store().baseline(SLUG) == "abc123"

    assert schema.current(elsewhere) == NEXT
    assert schema.backups(elsewhere) == [
        elsewhere.with_name(f"state.db.v{HEAD}.backup")
    ]
    assert not workspace.exists()

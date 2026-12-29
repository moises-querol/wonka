# Contributing to Wonka

## 1. Set up

Work from a checkout:

```bash
git clone https://github.com/moises-querol/wonka.git
cd wonka
make install
```

`make install` checks for git, the GitHub CLI, make, curl, Podman, passt, and
uv, installs what is missing with apt, dnf, or Homebrew (without make, run
`./install.sh`), and installs the checkout's `wonka` command. Run on a
terminal, it then runs `wonka setup`, which also installs Tab completion.
`make reinstall` replaces the installed command with the checkout's current
code, and `make update` pulls the latest code first.

`uv run` creates and updates the development environment by itself, so tests
and lint need no install step, except for ShellSpec below. Use `uv run wonka`
to run the checkout's code directly instead of the installed command.

`make test` also needs [ShellSpec](https://github.com/shellspec/shellspec),
which runs the specs of `install.sh` in `spec/` and which `make install` does
not install. Install the version CI pins into `~/.local`:

```bash
curl -fsSL https://git.io/shellspec | sh -s 0.28.1 --yes
```

`make install` also installs a pre-commit hook, which every worktree of the
clone shares; in another clone, run `uv run pre-commit install`. Each commit
then runs the `.pre-commit-config.yaml` hooks on its files: they fix
whitespace, apply Ruff's fixes and format to `src/` and `tests/`, and stop on
invalid YAML or TOML, large files, or a private key. Every hook runs a tool
locked in `uv.lock`, so they work offline.

CI also scans the whole git history for secrets with
[gitleaks](https://github.com/gitleaks/gitleaks), which is not a Python package
and so is no hook. A fake credential a test needs goes in `.gitleaksignore`, by
the fingerprint the failed scan prints, or in the allowlist of `.gitleaks.toml`.

### 1.1 Dev mode

`WONKA_DEV=1`, in the environment or a worktree's `.env`, turns on dev mode
for `uv run wonka`. It changes one thing: trying a branch's code on your real
workspace never upgrades `wonka.db` past what the installed Wonka reads.

- Run from a git checkout on a branch other than `main`, when `wonka.db` is
  behind the branch's schema, Wonka copies it to `wonka.db.branch-<branch>`,
  and upgrades and uses the copy.
- Later commands on that branch use its copy without copying again.
- A detached HEAD counts as a branch, named `detached-<commit>`.
- Each command that uses a copy prints its path once on stderr.
- From `main`, from an installed `wonka`, or with `wonka.db` already at the
  branch's schema, dev mode changes nothing.
- Without dev mode, a branch whose schema `wonka.db` is behind stops every
  command that opens it, and changes nothing, rather than upgrade it.
- `1` and `true` turn it on; unset, empty, `0`, and `false` leave it off;
  any other value stops every command.
- What a branch writes to its copy stays there; delete the copy when the
  branch is done with it.
- Add any new effect of dev mode to this list.

## 2. Commands

```bash
make test       # the shell specs, then uv run pytest -n auto
make test-shell # only the ShellSpec specs of install.sh
make test-slow  # the timing tests marked slow, which make test leaves out
make lint       # what CI runs: pyright, then the pre-commit hooks on every file, fixing what they can
make docs       # build the documentation site into site/, failing on broken links
make docs-serve # preview the documentation site locally; DOCS_ADDR=localhost:8001 picks another port
```

The `dev` dependency group provides Zensical and pyright's Node, so after
`uv sync` these run offline, such as in Wonka's own sandbox.

`docs/schema/wonka.v1.json`, the JSON Schema of a repository's `.wonka.yaml`,
is written from the code; after changing a key, write it again with
`uv run python -m wonka.repository_schema > docs/schema/wonka.v1.json`, or a
test fails.

## 3. Add a schema migration

The store's schema changes only through an Alembic revision:

- Never edit a revision a release shipped: a database records only the
  revision it reached, so an edited one never runs where it is needed.
- A revision that moves data keeps a frozen copy of the code it runs rather
  than importing it, so a later change to that code leaves it as shipped.
- Prefer additive revisions: add the new shape and move the data in one
  release, and drop the old shape in a later one.

To add one:

1. Change the tables in `src/wonka/store/tables.py` first, and the schema
   diagram in `docs/ARCHITECTURE.md` with them.
2. Bring a scratch database to the current head, and let Alembic write the
   revision from the difference, with the next number:

   ```bash
   uv run alembic upgrade head
   uv run alembic revision --autogenerate -m "<what changes>" --rev-id 0002
   ```

3. Review the generated `upgrade()` and `downgrade()`. Autogenerate misses
   changes to CHECKs, generated columns, and partial indexes' `WHERE`, so add
   those by hand; write data moves with `op.execute(...)`; alter tables with
   `op.batch_alter_table(...)`, as SQLite alters little in place.
4. Make `downgrade()` restore the schema before, keeping the data it can hold.
5. A revision that only changes the schema needs no test of its own: the
   round trip of every revision in `tests/store/test_sqlite_downgrades.py`
   picks it up by itself.
   - A revision that moves data gets its own file,
     `tests/store/test_sqlite_<name>_revision.py`, which names it and the one
     before it, and checks the data both ways.
   - No other test names a shipped revision; one that needs revisions past
     the head takes `HEAD` and `after_head()` from `tests/revisions.py`.
6. Check that `uv run alembic heads` prints one head and `uv run alembic
   check` finds nothing to do, then try `uv run alembic downgrade -1` and
   `uv run alembic upgrade head` on the scratch database.

## 4. Measure the store at a team's volume

`scripts/store_scale.py` builds a store at the head schema with generated
issues, then times `save_log` and the history reads on it: each key's read
for the busiest and the quietest repository and for the owner, then the
busiest repository's whole history, as `status --history` reads it.
Measure 4,000 pull requests a day with 365 days of logs and of history, the
defaults:

```bash
uv run python scripts/store_scale.py build reports/store-scale-workspace
uv run python scripts/store_scale.py measure reports/store-scale-workspace
```

- `build` takes an empty folder; `--pull-requests-per-day`, `--log-days`,
  `--history-days`, and `--repositories` change the volume.
- The rows are as many as the volume makes; texts are shorter than real
  ones, about 10 GB in all. `Shape` in the script states every proportion.
- `measure` prints each call's median and slowest time, and writes
  `reports/store-scale-<time>-<commit>.json`: the timings, the plan of every
  statement each call ran, and the size of each table and index.
- Measure on a committed tree; `reports/` is git-ignored, so a run's report
  stays out of git.
- Timings varied up to 1.7x between two runs on one workstation, so compare
  plans and orders of magnitude, not milliseconds.

## 5. Release a version

Wonka is published to PyPI as `wonka-factory`; the import package and the
command stay `wonka`. To release:

1. Review the open release pull request, `chore(main): release <version>`.
   `.github/workflows/release.yml` runs release-please on every push to
   `main`, which keeps that pull request up to date: it picks the next
   version from the commits since the last release, writes it to
   `pyproject.toml`, `uv.lock`, and `.release-please-manifest.json`, and adds
   the release to `CHANGELOG.md`. Do not edit those versions by hand.
2. Merge it when you want to release. release-please then creates the tag
   `v<version>` and the GitHub release.
3. `.github/workflows/publish.yml` builds the distributions, uploads them to
   TestPyPI, and waits. Approve the `pypi` deployment on the run's page to
   upload the same files to PyPI. The run then builds the container image
   from that wheel and pushes `ghcr.io/moises-querol/wonka:<version>` and
   `:latest`.

A `feat` bumps the minor version, and a `fix`, `perf`, `revert`, or `docs`
commit the patch version. Before 1.0.0 a breaking change bumps the minor
version too. Commits of other types alone open no release pull request. To
choose the version yourself, such as 1.0.0, merge a commit with the footer
`Release-As: <version>`.

A tag that does not match the version in `pyproject.toml` fails the build
and publishes nothing.

### 5.1 One-time release setup

Only a maintainer can do this, in the PyPI, TestPyPI, and GitHub settings:

1. On PyPI, under **Your account → Publishing → Add a new pending
   publisher**, add a GitHub publisher for the project `wonka-factory`:
   owner `moises-querol`, repository `wonka`, workflow `publish.yml`,
   environment `pypi`.
2. On TestPyPI, add the same pending publisher with environment `testpypi`.
3. In the repository's **Settings → Environments**, create `testpypi`, and
   `pypi` with **Required reviewers** set to the maintainers who approve
   releases.
4. Create a fine-grained personal access token limited to this repository,
   with **Read and write** on **Contents**, **Pull requests**, and **Issues**
   (for the labels release-please puts on its pull request). Save it under
   **Settings → Secrets and variables → Actions** as the repository secret
   `RELEASE_PLEASE_TOKEN`, and replace it before it expires: without a valid
   token the release workflow fails. The run's own `GITHUB_TOKEN` cannot stand
   in, because GitHub starts no workflow for a tag or pull request it creates.

The first upload turns each pending publisher into the project's trusted
publisher. No PyPI token is stored anywhere. The image pushes with the run's
own `GITHUB_TOKEN`; its first push creates the `wonka` package on GHCR,
private until a maintainer makes it public in the package's settings.

## 6. Agent skills

Each folder under [`skills/`](skills/) is one skill in the Agent Skills
format: a `SKILL.md` whose front matter has only the format's fields, with
`name` matching the folder. `tests/test_skills.py` checks that. Write skills
any agent can follow:

- Name commands, such as `gh issue create`, never one agent's tool names.
- Say what to do when the agent cannot run commands, such as giving the user
  the text and a link.
- Keep them standalone: no Wonka, uv, or packages. A script may use `python3`
  with its standard library only. A skill may use a `wonka` command when one
  is reachable, as `manage-wonka` does, but must work without it.

## 7. Issues, commits, and pull requests

Issues and pull requests use the templates in [`.github/`](.github/). Code
style, commit messages, and documentation rules are in
[`AGENTS.md`](AGENTS.md), which coding agents read too.

`moises-querol/wonka-roadmap#<number>` in a commit or pull request refers to a
planned issue in the [roadmap](https://github.com/moises-querol/wonka-roadmap).
Comment on planned work there; open new bugs and feature ideas here.

# Contributing to Wonka

## Set up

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
and lint need no install step. Use `uv run wonka` to run the checkout's code
directly instead of the installed command.

`make install` also installs a pre-commit hook, which every worktree of the
clone shares; in another clone, run `uv run pre-commit install`. Each commit
then runs the `.pre-commit-config.yaml` hooks on its files: they fix
whitespace, apply Ruff's fixes and format to `src/` and `tests/`, and stop on
invalid YAML or TOML, large files, or a private key. Every hook runs a tool
locked in `uv.lock`, so they work offline.

### Dev mode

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

## Commands

```bash
make test       # uv run pytest -n auto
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

## Add a schema migration

The store's schema changes only through an Alembic revision; the rules a
revision follows are in `docs/ARCHITECTURE.md`.

1. Change the tables in `src/wonka/store/tables.py` first.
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
5. Add no test for the revision itself: the round trip of every revision in
   `tests/store/test_sqlite_downgrades.py` picks it up by itself. No test
   names a shipped revision; one that needs revisions past the head takes
   `HEAD` and `after_head()` from `tests/revisions.py`.
6. Check that `uv run alembic heads` prints one head and `uv run alembic
   check` finds nothing to do, then try `uv run alembic downgrade -1` and
   `uv run alembic upgrade head` on the scratch database.

## Measure the store at a team's volume

`scripts/store_scale.py` builds a store at the head schema with generated
issues, then times `save_log` and the estimate's history
reads on it: each key's read for the busiest and the quietest repository and
for the owner, then every figure of the busiest repository.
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
- `benchmarks/store-scale-20261217T233315Z-2d31a3b.json` is the reference
  report: the defaults, measured on one workstation before any store change
  for that volume. Timings varied up to 1.7x between two runs, so compare
  plans and orders of magnitude, not milliseconds.

## Import a workspace from before the store

Once, after upgrading from a Wonka that kept its state in files, import a
workspace's logs, plans, lessons, baselines, daily token counts, and outage
into its store. Run it from a checkout while no Wonka command runs:

```bash
uv run python scripts/migrate_workspace.py --dry-run  # count what would be imported
uv run python scripts/migrate_workspace.py            # import it
```

`--workspace PATH` names another workspace than the configured one. The
script prints how many of each it imported, names each file it skipped and
why, and leaves every file as it was. Each lesson keeps the source its line
names: `(#N)` or `(owner/repository#N)` an issue on the configured GitHub
host, `(compiled)` a compilation, and none a person. A `report.md` is skipped,
as the store keeps no report. What the store holds already is kept, so running
it again imports nothing. It exits 1 when a file cannot be imported,
such as a `log.json` that is not valid JSON or a folder that is not an issue;
fix or remove that file and run it again.

## Release a version

Wonka is published to PyPI as `wonka-factory`; the import package and the
command stay `wonka`. To release:

1. Bump the version, such as `uv version --bump patch` (or `minor`, `major`).
2. Commit, tag `v<version>`, and push the tag:

   ```bash
   git commit -am "chore: release $(uv version --short)"
   git tag "v$(uv version --short)"
   git push origin main "v$(uv version --short)"
   ```

3. `.github/workflows/publish.yml` builds the distributions, uploads them to
   TestPyPI, and waits. Approve the `pypi` deployment on the run's page to
   upload the same files to PyPI. The run then builds the container image
   from that wheel and pushes `ghcr.io/moises-querol/wonka:<version>` and
   `:latest`.

A tag that does not match the version in `pyproject.toml` fails the build
and publishes nothing.

### One-time release setup

Only a maintainer can do this, in the PyPI, TestPyPI, and GitHub settings:

1. On PyPI, under **Your account → Publishing → Add a new pending
   publisher**, add a GitHub publisher for the project `wonka-factory`:
   owner `moises-querol`, repository `wonka`, workflow `publish.yml`,
   environment `pypi`.
2. On TestPyPI, add the same pending publisher with environment `testpypi`.
3. In the repository's **Settings → Environments**, create `testpypi`, and
   `pypi` with **Required reviewers** set to the maintainers who approve
   releases.

The first upload turns each pending publisher into the project's trusted
publisher. No PyPI token is stored anywhere. The image pushes with the run's
own `GITHUB_TOKEN`; its first push creates the `wonka` package on GHCR,
private until a maintainer makes it public in the package's settings.

## Agent skills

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

## Issues, commits, and pull requests

Issues and pull requests use the templates in [`.github/`](.github/). Code
style, commit messages, and documentation rules are in
[`AGENTS.md`](AGENTS.md), which coding agents read too.

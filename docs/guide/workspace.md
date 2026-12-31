# Workspace

## What the workspace holds

```text
~/.wonka/workspace/
  wonka.db      # every issue's plan and log, and each repository's
                # lessons, test baseline, and daily token count
  wonka.db.v<N>.backup  # the database as it was before an upgrade or a
                        # downgrade changed its schema from revision N
  wonka.db.branch-<branch>  # a branch's copy of wonka.db, in dev mode,
                            # as CONTRIBUTING.md describes
  locks/        # one file per issue a command holds, and the schema's two
  <owner>/<repository>/<number>/
    repo/       # the issue's clone, on its branch
    candidates/ # the clones a plan read when it may change several
```

- Deleting an issue's folder only deletes its clones: the next call clones
  again and goes on from the issue's log.
- `[paths]` `database` puts the database elsewhere, such as on a backed-up
  disk while the clones stay on fast scratch space. Its backups, branch copies,
  `-wal` and `-shm` files, and its schema locks go beside it; the clones and the
  issue holds stay in the workspace.
- When the configured database is missing but `<workspace>/wonka.db` exists,
  every command stops with an error that names both, and starts no empty
  database. Stop Wonka and copy the old file to the new path to move it.

## The database

`wonka.db` is SQLite. Its tables, for a look with `sqlite3`:

- `repositories`: each repository, by host, owner, and name.
- `issues`: each issue's log, one column per field, and its plan, its parent
  issue when Wonka filed it for a split, and when it was first saved, last
  saved, and finished. A list or larger field, such as `criteria`, is JSON.
- `runs`: each run of an issue's log.
- `code_steps`: each process that ran an issue's code, with the run it ran
  in, if any.
- `issues.plan`: the plan split at its `## ` headings, as JSON, so
  `sqlite3 wonka.db "SELECT json_extract(value, '$.title') FROM issues,
  json_each(plan, '$.sections') WHERE number = 42"` lists a plan's
  headings.
- `lessons`: each lesson, its kind, its status (`active`, `archived`, or
  `disabled`), and where it came from: the issue it was learned on, a
  compilation, or a person.
- `baselines`: the default-branch tree whose tests last passed.
- `usage`: what model calls used per UTC hour, issue, role, model, and effort.
- `outages`: each model whose provider refused, why, and since when.
- `messages`: a digest of the last message `work` printed on each issue.
- `history`: one row per finished issue and model, which
  `wonka status --history` reads; written as the pull request's merge or
  close is recorded.
- `alembic_version`: the revision of the schema.
- An issue a lesson was learned on keeps an empty row after `clean --purge`,
  so the lesson still names it.
- An existing workspace's files from before the database are not read, so its
  issues start from scratch until a script imports them once, as
  `CONTRIBUTING.md` describes.

## Upgrades and downgrades

- A Wonka that changes the database's schema upgrades it on its first command
  and keeps a copy from before, which it checks before it changes anything.
- Upgrading is safe while Wonka runs. The first command of the new Wonka waits
  for the running steps to finish, while no new step starts, then upgrades.
- A command of the older Wonka still running then stops with an error that
  says to upgrade and exits 1. `serve` keeps the deliveries it had not
  finished, and systemd starts it again on the new version; the next pass of
  `work` runs the new version.
- To go back to the older Wonka, downgrade the database with the newer one
  first, as [Go back to an older Wonka](#go-back-to-an-older-wonka) describes.
- When a downgrade fails, or you would rather lose the work done since the
  upgrade, stop every Wonka command, delete `wonka.db-wal` and `wonka.db-shm`
  if they are there, and put the copy back as `wonka.db` instead.

### Change the schema by hand

`wonka db` shows and changes the schema revision of the configured database,
or of `PATH/wonka.db` with `--workspace PATH`, and prints its path; in dev mode that is a
branch's copy, when it uses one:

```bash
wonka db current            # the database's revision, and this Wonka's head
wonka db history            # every revision, oldest first, marking the current one
wonka db upgrade [<rev>]    # upgrade now, to the head or to <rev>
wonka db downgrade <rev>    # take it back to an older <rev>, or to base
```

- `upgrade` is rarely needed: every command upgrades the database to its head
  when it first opens it.
- `downgrade` prints the revisions it undoes and asks before it starts, since
  it drops what the older schema cannot hold, such as a new column's data;
  `--yes` skips the question, which a run without a terminal needs.
- Both wait for running steps and copy the database first, as an upgrade
  does, and print the copy's path. A downgrade to `base` drops every table.

### Go back to an older Wonka

1. Stop `wonka serve` and the `work` timer.
2. Run `wonka db downgrade <rev>` with the newer Wonka, naming the revision the
   older Wonka's `wonka db current` printed as its head.
3. Install the older Wonka and start them again.

Run in the other order, the downgrade is undone: a newer Wonka upgrades the
database again when it opens it. A newer Wonka still running stops with an error
naming both revisions and exits 1.

## Clean up

`wonka clean` looks up the pull request of each issue not yet finished, and
deletes what [Data Wonka keeps](data.md) says is due.

- `wonka work` runs the same clean-up after a pass has taken its issues, when
  none ran in the last 24 hours, by `work` or by `wonka clean`.
- A clean-up that fails in `work` is logged, fails neither the pass nor its
  issues, and runs again a day later.
- Each clean-up, by `work` or by `wonka clean`, counts from when it started,
  whether it then succeeded or failed.
- Run `wonka clean` yourself to clean up now, or with `--purge`.

The clean-up also:

- reads the checks, reviews, and mergeability of each pull request still open
  from the code host, which replace what `serve` recorded;
- clears the leftover sandbox containers and pulls the toolchain images again,
  as [Safety](safety.md) describes;
- refreshes the database's query statistics.

It leaves open pull requests, issues without one, folders in use, and the
host's branches alone.

- Before it deletes the clone of unfinished work whose pull request merged, it
  learns implement lessons from it with the `lessons` role's model; when that
  fails, the clone stays and the next `clean` tries again.
- A pull request it cannot look up, such as one on a repository the GitHub App
  is not installed on, is named and keeps its clone, and the other issues are
  still cleaned.

To delete every finished issue's folder, log, and plan now, with those of the
sub-issues Wonka filed for them, and every database copy:

```bash
wonka clean --purge
```

## Debug in the sandbox

`wonka sandbox` opens an issue's clone in the container Wonka runs its code in,
so you can see what a run saw. It needs a clone of the issue:

```bash
wonka sandbox <owner>/<repository>#<number>
```

### Run one command

Leave the shell with `exit`. To run one command instead, and exit with its exit
code, put it after `--`. Shell syntax such as `&&` needs its own `bash -c`:

```bash
wonka sandbox <owner>/<repository>#<number> -- make test
wonka sandbox <owner>/<repository>#<number> -- bash -c 'make lint && make test'
```

In a repository with several toolchains, `--folder` opens the container of
one folder's toolchain, working in that folder; the root's is the default:

```bash
wonka sandbox <owner>/<repository>#<number> --folder web -- npm test
```

The container has no network, as for tests. Add `--install` for the network and
uv cache of a dependency install:

```bash
wonka sandbox <owner>/<repository>#<number> --install -- uv sync --frozen
```

### What the sandbox keeps and locks

- **It holds the issue.** It refuses to start while Wonka works on the issue. Until
  you leave, a second `wonka sandbox` on it is refused, and `work` and `serve` print
  that the issue is in use and skip it, so a step a webhook asks for meanwhile waits
  for the next `work` run.
- **It stops after an hour,** even in the middle of a session.
- **Your changes are lost when the container exits,** so a command such as
  `rm -rf` cannot harm the clone. Each `-- <command>` is its own container, so
  join commands that build on each other with `bash -c`. Add `--write` to keep
  changes to the clone, for the next run to work on; `--install` keeps them too:

  ```bash
  wonka sandbox <owner>/<repository>#<number> --write -- ruff format .
  ```

- **`.git` is read-only,** so commit from the clone on this machine.

# Wonka: Architecture

This document explains what each part of Wonka does and how the parts work
together, and why they work that way. It is written for contributors.

It leaves out what the code already says. What Wonka does for its users, and how
to install, configure, and run it, is in the
[README](https://github.com/moises-querol/wonka#readme) and the [user
guide](GUIDE.md).

**Contents**

1. [Overview](#1-overview)
2. [Code layout](#2-code-layout)
3. [Configuration and models](#3-configuration-and-models)
4. [The forge and git](#4-the-forge-and-git)
5. [Workspace and state](#5-workspace-and-state)
6. [Planning](#6-planning)
7. [Carrying out a plan](#7-carrying-out-a-plan)
8. [Installing packages](#8-installing-packages)
9. [Publishing and merging](#9-publishing-and-merging)
10. [Lessons](#10-lessons)
11. [Working on many issues](#11-working-on-many-issues)
12. [Webhooks](#12-webhooks)
13. [Supporting commands](#13-supporting-commands)
14. [Agents and tools](#14-agents-and-tools)
15. [Security boundaries](#15-security-boundaries)
16. [Code under test](#16-code-under-test)
17. [Errors and logging](#17-errors-and-logging)
18. [Testing](#18-testing)

## 1. Overview

Wonka turns an issue on its code host into a reviewed pull request. `plan` and
`apply` do the work on one issue; `work` and `serve` drive them for many.

| Command | Acts on | Its part |
| --- | --- | --- |
| `plan` | One issue | Writes the plan and saves it in the store |
| `apply` | One issue | Carries out the plan, then follows up on its pull request |
| `work` | Every labelled issue | Takes the next action on each, once, then cleans up as `clean` does once a day |
| `serve` | The issues a webhook delivery concerns | Takes the next action on each as deliveries arrive |
| `status`, `usage` | The store | Print what it holds |
| `clean` | Finished issues | Deletes what they leave behind |
| `sandbox` | One issue's clone | Opens it in its container |
| `db` | The store's database | Shows or changes its schema revision |
| `setup`, `doctor` | The installation | Configure it and check it |

```text
          the forge: GitHub today (issues, pull requests, checks, comments)
               ▲                              │
     git, gh   │                              │ webhooks
               │                              ▼
  ┌────────────┴───────────┐        ┌───────────────────┐
  │ git layer              │        │ serve             │
  │ repository, forge      │        │ queue, workers    │
  └────────────▲───────────┘        └─────────┬─────────┘
               │                              │
  ┌────────────┴──────────────────────────────▼─────────┐
  │ plan · apply · work      (one issue per worker)     │
  │   agents ── tools ── the issue's clone              │
  └────────────┬────────────────────────────────────────┘
               ▼
     ~/.wonka/workspace: clones, and wonka.db (store/)
```

### 1.1 Principles

- **Agents edit files; Wonka does everything else.** Planning, implementing,
  reviewing, refactoring, and resolving conflicts are tool-calling agents that
  work on a clone. Every git and code-host operation is Wonka's own code, in
  one package.
- **State lives in the store.** The clone, and the issue's log and the
  repository's lessons in the store, carry everything between calls. Agents
  keep no conversation between runs, so any call can resume where the last
  stopped.
- **One mechanism per job.** There is no custom tool dispatcher, output schema,
  agent graph, worktree, or rollback. The optional Podman sandbox is one wrapper
  around the processes that run a clone's code.
- **Untrusted text stays fenced.** Issues, comments, CI output, and repository
  files reach a model only inside fixed tags, and never decide which tools or
  commands exist.

## 2. Code layout

Most commands have their own package, named after them. Only the main files
are listed; each module's docstring says what it does.

```text
src/wonka/          # the package
  cli.py            # the command-line interface, its short flags, and hidden commands
  completion.py     # the Tab completion scripts, built from cli.py's parser
  config.py         # the settings the config file gives
  settings.py       # the settings shared by the commands
  defaults.toml     # the shipped config: each toolchain's image and version
  providers.py      # model providers, with no model SDK
  models.py         # the chat models built from the settings
  agent.py          # the agent runner and its limits
  tools.py          # the agents' tools, limited to one clone
  environment.py    # running a clone's own code: install, tests, linter
  toolchain.py      # the image and commands of each toolchain
  services.py       # the systemd units, for `setup` and `doctor`
  lessons.py        # the lessons learned on a repository
  plan/             # the `plan` command, and reading a plan
  apply/            # the `apply` command
  work/             # the `work` command, its daily clean-up, and status comments
  serve/            # the `serve` command: webhooks, queue, and workers
  clean/            # the `clean` command, and retention
  status/ usage/ db/ setup/ doctor/  # the other commands
  git/              # the forge interface, and the only code that runs git and gh
  store/            # the only code that reads or writes Wonka's state
  workspace/        # an issue's folder, its log, and its budget
  sandbox/          # the Podman containers that run a clone's code
  lockfiles/        # the packages an install fetches
  dependencies/     # the checks and approval of new packages
  prompts/          # the prompts, and the fencing of untrusted text
skills/             # Agent Skills for people's coding agents
tests/              # the tests, in the same folders as the package
spec/               # the ShellSpec specs of `install.sh`
docs/               # this site, and the `.wonka.yaml` schema
scripts/            # development scripts
deploy/             # systemd units for `serve` and `work`
profiles/           # the commented-out profiles example setup copies
dockerfiles/        # the optional image of Wonka itself
.github/workflows/  # CI, releases, and the documentation site
SECURITY.md         # how to report a vulnerability
```

## 3. Configuration and models

### 3.1 The config file

- It is never read from a clone: a clone's code is untrusted, and the file
  decides which branches Wonka force-pushes.
- It is checked completely when loaded, with the keys of the models a command
  will use, so a mistake stops the command before anything is cloned.
  `doctor` reports the same problems as checklist lines instead.
- It is read over the shipped `defaults.toml`, the only place that names an
  image or registry, so updating an image is a config change, not a release.

### 3.2 The repository's file

A target repository's `.wonka.yaml` changes the settings of the steps on it.

- It is always read from the default branch, once the clone is fetched.
- Its values apply to that step alone, so steps on several repositories can
  run at once. The operator's limits are applied last.
- An issue's `Base:` line outranks the file's base branch. It is read until
  the issue has a plan, which records it in the issue's log.
- One table of keys defines the validator and the published JSON Schema.

### 3.3 Models and providers

- Each agent or model call has a role, and each role runs one profile: a model
  and all its tuning.
- A provider is an address, a key, and one of four APIs: OpenAI chat
  completions, OpenAI Responses, Anthropic Messages, or Gemini's own. Adding
  one takes a config table and no code.
- Wonka smooths over how providers differ: the names of effort levels, the
  reasoning some need sent back, token counts, and output caps.
- Every answer is streamed, so a timeout waits for its next piece. The agent's
  time limit stops a model that never ends.
- Every retry is Wonka's own and is logged. A request is retried only when it
  fails before its answer began, and never for a spent quota.

### 3.4 Model SDKs

Importing the model SDKs takes seconds, so a command that calls no model never
imports them. A test fails on any it loads.

- Only `models.py`, `agent.py`, `model_errors.py`, and the modules that import
  them may import a model SDK: `anthropic`, `openai`, `google.genai`, and the
  LangChain packages.
- `config.py`, `settings.py`, and the store read model settings from
  `providers.py`, which imports no SDK.
- The CLI imports a command's module only when that command runs, and `clean`
  imports the learning step only when a merged issue is left to learn from.
- A command that calls a model wraps its `run` in `model_errors.explained`,
  which turns a provider's error into the `ModelCallError` the CLI prints.

## 4. The forge and git

One package is the only place that runs `git` or `gh`. Commands call it; agents
have no access to it.

- `git/forge.py` declares `Forge`, the protocol of every operation Wonka runs
  against its code host: issues, comments, labels, pull requests, reviews and
  threads, checks and their logs, repository contents, the current user, and
  the webhook contract.
- The records those operations return carry no host's names. `Host` and
  `DEFAULT_HOST` describe its address, and `PullRequest.external_id`,
  `Check.details_url`, `Check.has_log`, `Check.integration_id`, and
  `RequiredCheck.required_integration_id` name what they hold.
- `GitHub` in `git/github.py`, with its `Merging`, `Pushes`, and
  `RequiredChecks` mixins, is the only implementation today. `gh` and the
  GitHub API stay inside `git/`.
- `build` in `git/forge.py` is the only place that constructs a host.
  `settings.forge()` reads the config and calls it, so a command, the server,
  and an agent tool receive a `Forge`.
- A new host implements `Forge`, adds its class to `build`, and adds its own
  words to `Terms`. Nothing outside `git/` names a host, except `setup` and
  `doctor`, which stay GitHub-only for now.
- The forge owns its webhook headers, the check of a delivery's signature, and
  the terms prompts use, so `serve` reads no host's header name.

### 4.1 Requests and retries

- Every request to the forge or a remote is tried up to four times, with growing,
  randomized waits that are longer after a rate limit.
- Reads, pushes, and requests that repeat harmlessly are retried after any
  passing failure.
- A `POST` or `PUT`, which could comment or merge twice, is retried only when
  the forge certainly did not carry it out: a rate limit, or a connection that
  never opened.
- Other failures, such as a 404 or a refused login, are raised at once.
- A server or network failure that outlasts the retries is an `UnavailableError`. The
  retries stay short, because the next pass of `work` is the retry for a longer outage.

### 4.2 Clones and branches

- Each issue has its own clone. Clones are blobless, so they are fast but keep
  full history.
- The base branch is set when a clone is opened, so everything measured against
  it uses the same branch.
- A branch catches up with its base by rebase or merge. An update that conflicts
  is aborted, leaving the branch as it was, and the run then
  [resolves it](#77-resolving-conflicts).
- Whether a branch conflicts is found without changing it, by merging in memory
  with `git merge-tree --write-tree`, which needs git 2.38 or later.
- A rebase can stop on a commit when that merge does not conflict. The update
  that starts the run finds it, and the run resolves it.
- A false alarm costs a `conflicts` run whose update applies without the rebase
  agent.

### 4.3 The GitHub forge

- Almost everything goes through `gh api`. Draft changes and review threads use
  GraphQL, since REST can neither change a draft nor show threads.
- A commit's checks are its check runs together with the latest commit status
  of each context, which has no Actions log.
- The checks a base branch requires come from two reads that need no admin
  rights:
  - `GET /repos/{owner}/{repo}/branches/{branch}`, whose `protection` summary
    holds classic protection's required checks;
  - `GET /repos/{owner}/{repo}/rules/branches/{branch}`, whose
    `required_status_checks` rules come from every active ruleset.
- A required check that no check of its name, and of its App when it names
  one, meets joins the head's checks as pending, with the status `expected`.
  A commit status names no App, so one posted by any App meets it.
- A failed Actions job with no steps never started. Only its annotations say why,
  so they are read for such a job and no other.
- A failed Actions job's log is cut to the part before its last error, since the
  steps after a failure say nothing about it.
- One command, installation, and workspace work with one host, github.com or a
  GitHub Enterprise one today. References accept only URLs on that host.
- `.` and `..` are refused as names, since names become folders.
- Forks are out of scope by decision: Wonka is for repositories its user can
  push to.

### 4.4 Whose comments count

- A comment is read when its author's repository role or login is trusted. Only
  the roles the user guide lists can be trusted, since anyone has a wider one on
  a public repository.
- Untrusted comments never reach a model, nor do comments carrying Wonka's reply
  marker, whoever posted them.
- `/wonka` commands never reach one either, except the guidance of a
  `/wonka plan`, which is fenced as a comment.

### 4.5 Identity

Wonka acts through an account, chosen per command: the user's own login or a
GitHub App. It supplies credentials, the identity of commits, and the name that
signs posts.

- The identity reaches each git command through that command's environment.
- Wonka's git commands never read the host's global or system git configuration,
  so a URL rewrite there cannot send a push over the user's SSH key, and nothing
  there signs or names a commit as the user.
- Commits a rebase replays keep their author and are committed under Wonka's
  identity.

### 4.6 Credentials

- They travel only through the environment of the command that needs them, so no
  token is stored in a clone or passed as an argument. A missing one fails fast
  instead of prompting.
- Every git command in a clone gets the `gh` credential helper and the account's
  token. A clone is partial and downloads file contents on demand, so even a
  local rebase, merge, or diff may need to authenticate.
- A GitHub App signs a short-lived request with its private key and exchanges it
  for an installation token limited to one repository.
- That token is kept per repository and renewed before it expires, so a call
  longer than an hour keeps working. It never appears in Wonka's own
  environment, arguments, log, or errors.
- An App that is misconfigured, or not installed on the repository, stops the
  command before anything is cloned.

## 5. Workspace and state

Each issue has its own folder of clones under its repository's, whose layout
is in the user guide. Everything else Wonka keeps is in the store. Issues that
change one repository share only its lessons, test baseline, and daily token
budget.

### 5.1 The store

- `store/` is the only code that reads or writes Wonka's state. Commands ask
  it for a log, plan, or lesson by name; it exposes no SQL, transaction, or
  connection, so moving to another database changes `store/` alone.
- It keeps one SQLite database: `[paths]` `database`, `wonka.db` at the root
  of the workspace by default.
- The issue holds stay in the workspace's `locks/` wherever the database is;
  the schema locks, backups, and branch copies sit beside the database.
- `SQLiteStore` in `store/sqlite.py` joins one class per concern:
  - `sqlite_base.py`: connections, transactions, schema upgrades, and the
    repository rows;
  - `sqlite_issues.py`: the issue rows, with their logs, plans, and parents;
  - `sqlite_lessons.py`: the lessons;
  - `sqlite_locks.py`: the holds;
  - `sqlite.py` itself: summaries, pull requests, baselines, usage, history,
    outages, messages, and the last pass and clean-up.
- The SQL of single tables lives in modules beside them, such as
  `lesson_rows.py` and `event_rows.py`.
- Readers never wait for a writer, and each operation that reads before it
  writes is one transaction, so concurrent `serve` workers and `work` passes
  never lose each other's writes.
- `status`, `clean`, and `work` find issues in the store.
- One exception: `clean` lists the issue folders left on disk, to find
  clones that are due. It deletes a folder only when the store holds its
  issue as finished.
- A read that selects issues costs the rows it returns, not the store:
  - `status`, without `--all`, and the cache clean-up read the unfinished
    issues through the `issues_unfinished` index.
  - `clean` reads the logs of three sets of issues: the unfinished ones; the
    finished ones last updated `record_days` ago or more, through
    `issues_by_repository`, since `issues_by_finished` has no `updated_at`;
    and the finished ones whose folder is still on disk.
  - A piece's split is found from its `parent_id`, reading that parent's
    plan alone.
- These selections name their index with `INDEXED BY`, as the planner would
  rather read a repository's issues in number order, all of them.
- The store's queries are `sqlite3` strings, not SQLAlchemy Core
  expressions. Core would have been used only if it was easier to review
  and type-check and no query was more than 10% slower. Measured on a
  generated store of 1.47 million issues, it fails both conditions:
  - Core renders no `INDEXED BY` for SQLite, so its query for one
    repository's unfinished issues reads the whole repository: 643 ms,
    against 4.6 ms for the string.
  - Compiled on each call, Core turns a 0.024 ms parent lookup into
    0.26 ms. On a SQLAlchemy connection, which caches what it compiles,
    the 11.3 ms query of old finished issues takes 13.2 ms.
  - Its columns are no better typed than the strings: `tables.py` builds
    most of them from names, and rows come back untyped.
  - The ORM is not used: Core covers every query, and no query needs a
    mapped object.
  - `tables.py` declares the schema as Core tables for Alembic only.
- The sandbox mounts only the clone and caches, so no agent can reach the
  database. Agents get the plan, lessons, and audit log in their requests.

### 5.2 The database schema

Times are ISO 8601 UTC text. The `UK` columns of a table are unique together.
A column marked "JSON" holds a list or a larger document of the issue's log as
JSON text. Usage and history name their issue by number, so they outlive it.

```mermaid
erDiagram
    repositories ||--o| baselines : repository_id
    repositories ||--o{ history : repository_id
    repositories ||--o{ issues : repository_id
    issues |o--o{ issues : parent_id
    repositories ||--o{ usage : issue_repository_id
    repositories ||--o{ usage : repository_id
    repositories ||--o{ lessons : repository_id
    issues |o--o{ lessons : source_issue_id
    issues ||--o| pull_requests : issue_id
    issues ||--o{ runs : issue_id
    issues ||--o{ code_steps : issue_id
    runs |o--o{ code_steps : run_id
    last_events {
        text kind PK
        text at
    }
    messages {
        text subject PK
        text digest
    }
    outages {
        text model PK
        text reason
        text detail
        text since
    }
    repositories {
        integer id PK
        text host UK
        text owner UK
        text name UK
    }
    baselines {
        integer repository_id PK, FK
        text tree
        text updated_at
    }
    history {
        integer repository_id PK, FK
        integer number PK
        text model PK
        integer tokens
        text outcome
        text planned_size
        text measured_size
        text toolchains
        integer runs
        integer working_seconds
        integer review_rounds
        integer pull_request
        text issue_opened_at
        text started_at
        text pull_request_opened_at
        text ended_at
        text recorded_at
    }
    issues {
        integer id PK
        integer repository_id FK, UK
        integer number UK
        integer parent_id FK
        text created_at
        text updated_at
        text finished_at
        text code_repository
        text status
        text branch
        text base
        text base_reported
        text plan_sha256
        text issue_sha256
        text head_commit
        text ci_reviewed_commit
        text draft_state
        text draft_pending
        boolean squashed
        boolean merge_refused
        integer bot_runs
        text bot_stop
        integer status_comment_id
        integer retry_after_run
        boolean cancelled
        text notice
        boolean issue_closed
        boolean history_recorded
        text closed_as_done
        boolean fresh_branch
        text repository_file_reported
        integer issue_number
        text issue_url
        text title
        integer pull_request
        text pull_request_url
        text waiting
        text waiting_phase
        text waiting_next_step
        text waiting_since
        text last_step
        text last_step_started_at
        text last_step_finished_at
        text last_step_error
        text reviewed_tree
        text reviewed_plan_sha256
        text measured_commit
        text measured_size
        text candidates "JSON"
        text criteria "JSON"
        text criteria_conflicts "JSON"
        text addressed_comments "JSON"
        text commands "JSON"
        text reacted_mentions "JSON"
        text planning "JSON"
        text status_labels "JSON"
        text settings "JSON"
        text merge_queue "JSON"
        text merged "JSON"
        text merged_lessons "JSON"
        text dependencies "JSON"
        text decisions "JSON"
        text superseded_work "JSON"
        text checks_not_reported "JSON"
        text plan
    }
    usage {
        integer issue_repository_id PK, FK
        integer number PK
        text hour PK
        text role PK
        text model PK
        text effort PK
        integer repository_id FK
        real seconds
        integer requests
        integer failed
        integer input
        integer output
        integer reasoning
        integer cache_read
        integer cache_write
    }
    lessons {
        integer id PK
        integer repository_id FK
        text kind
        text status
        text origin
        integer position
        text lesson
        integer source_issue_id FK
        text source_url
        text created_at
        text updated_at
    }
    pull_requests {
        integer issue_id PK, FK
        integer number
        text checks
        text checks_at
        text review
        text review_at
        text mergeable
        text mergeable_at
        text learned_at
    }
    runs {
        integer id PK
        integer issue_id FK, UK
        integer run UK
        text trigger
        text started_at
        text finished_at
        text outcome
        text body
    }
    code_steps {
        integer id PK
        integer issue_id FK
        integer run_id FK
        text step
        text command "JSON"
        text image
        integer exit_code
        boolean timed_out
        text output_tail
        text error
        text started_at
        text finished_at
    }
    alembic_version {
        text version_num PK
    }
```

- Each field of an issue's log is a column of `issues`, as
  `store/issue_columns.py` lists them; migration `0016` moves them out of the
  JSON column `log`, which it drops.
  - A field of one value has a typed column, such as `status`; a small object
    has one column per value, such as `last_step` and `last_step_error`; a list
    or larger document is a JSON column, such as `criteria`.
  - The typed columns come first, then the JSON ones, then `plan`, as SQLite
    reads a row from its start.
  - A row holds a log when `status` is not NULL; the partial indexes of
    `issues` say `status IS NOT NULL OR plan IS NOT NULL`.
  - `updated_at` is the log's `updated_at`, or when the plan was last saved
    if that is later.
  - `code_repository` is the log's `repository`, the one its changes go to.
- `code_steps` holds each process that ran an issue's clone's code, one row
  each; migration `0015` moves them out of the log, with no run.
  - `run_id` is the run under way, or NULL for one outside any run, such as
    an install or the baseline tests.
  - Its indexes on `issue_id` and `run_id` let deleting an issue or a run find
    its rows without a scan.

- `last_events` keeps the last time of each kind of event, in one row per
  `kind`; migration `0017` moves `last_pass` and `last_clean` into it.
  - `pass` is when the last `work` pass finished.
  - `clean` is when the last clean-up started, by `work` or by `wonka clean`.

### 5.3 The hold

A command that changes an issue holds it through the store, so two commands
never change one issue at once. The hold is a kernel `flock` on the issue's
file in `locks/`, which the kernel releases when the holder dies, so a hold is
never stale.

### 5.4 The issue's log

The log is the issue's status, the state `apply` resumes from, and the agents'
memory.

- It records the issue, each run with its rounds, tests, and verdicts, the
  comments already handled, the labels and comment Wonka put on the issue, and
  token usage.
- `status` decides what the next call does; `last_step` only names where the
  last call got to and any error it stopped on.
- The store keeps it in the columns of `issues` and the rows of `runs`, and
  returns it as one JSON object; `wonka status <issue>` prints it.
- Each process Wonka runs of the clone's code is a row of `code_steps`,
  saved as it starts and again as it ends; no load or save of the log reads
  or writes them. A person's `wonka sandbox` session stays out of it.
- Saved command output is cut to its last 4000 characters, after removing the
  credentials Wonka can recognize; that is a net, not a boundary.
- Its row and the runs that changed are saved in one transaction after every
  agent step and phase change, so a crash loses at most one step. The schema
  revision replaces a version of the log.
- It records a profile of the plan, and of the pull request once merged. Both
  classify files by the same rules, so the two compare directly.
- **The audit log** is what every implementation and review agent receives of
  it: the rounds of all runs, without usage or times. Past a size limit the
  oldest rounds are dropped, and the latest is always kept.

### 5.5 Usage and outages

- Usage holds requests, seconds, and tokens by kind, per UTC hour, issue,
  role, model, and effort. It is saved at every round boundary and as a call
  ends.
- A usage row holds a total, not an addition, so saving it again counts
  nothing twice. No price is kept, as prices change.
- The daily budget is the sum of a repository's usage of the UTC day.
- An outage is a model whose provider refused a call for lack of credit, and
  since when. The next calls check those models first, and end an outage once
  the provider answers or no role runs on the model.

## 6. Planning

`plan` takes an issue and saves its plan in the store.

### 6.1 How a plan is written

1. Wonka reads the issue and its trusted comments, and prepares a clone.
2. A read-only planning agent explores the clone.
3. The agent's final message is saved as the plan.

**The clone.** One on another branch than the base is left alone, because that
branch holds work in progress.

**The agent's request** holds the prompt, the issue, the guidelines, the lessons,
and the name and description of each of the repository's skills. No other
repository text is sent up front: the agent reads a skill's `SKILL.md` with its
tools when it needs it.

**The plan** follows fixed sections. The acceptance criteria are limited in
number, since the review later judges each one. A plan with no steps or no
criteria is not saved, unless it is one of the
[plans that are not carried out](#63-plans-that-are-not-carried-out).

### 6.2 Several candidate repositories

- When the issue may change several repositories, Wonka clones each into the
  issue folder's `candidates/<owner>/<repo>`.
- The agent's tools read each under its `<owner>/<repo>/` path, and it gets each
  repository's guidelines, skill index, and lessons.
- A plan to carry out names one under `## Repository`, and the log records it as
  the repository the issue changes. The work then clones it into the issue's own
  clone folder.

### 6.3 Plans that are not carried out

All are kept, so a person can read them and act:

- **Refused.** The plan refuses its issue.
- **Split.** `## Split` lists pieces, one pull request each. Every piece names its
  repository and criteria, what it shares with the others, and the pieces that
  merge first. `work` files them as [sub-issues](#115-split-issues). A split whose
  piece already names an issue is not saved, so only Wonka names them.
- **For a person.** It has no steps and leaves everything to a person under
  `## For a person`.
- **Already done.** It has no steps and finds the issue done under
  `## Already done`. `work` closes the issue once for each such plan.

## 7. Carrying out a plan

`apply` is a sequence of stages, and one call stops at the first that says
there is nothing more to do. It can be called at any time: it works out what to
do from GitHub, the clone, and the log.

### 7.1 Check the pull request

Before touching the clone, `apply` checks the pull request the log records.

- A merged one finishes the issue, once its profile has been read. The issue is
  closed when it is still open, as GitHub's closing keyword does not always close
  it, but only once per merge, so a person may reopen it.
- A closed one ends the call too, but is looked up again each time, so reopening
  it resumes the work.

### 7.2 Prepare the clone

1. A rebase or merge an interrupted call left behind is aborted, and a refactor a
   dead call left unfinished is discarded.
2. Wonka finds or creates the issue's branch. It adopts an existing one only under
   its own branch prefix, so a branch someone else made is never taken over.
3. The clone's branch is reset to the remote one, dropping uncommitted changes
   and commits only the clone held, which the log names.
4. Wonka checks whether the branch conflicts with its base, and detects the
   toolchains.

The remote branch is the source of truth. The clone's is never rebased or merged
onto it, so the run goes on from whatever a person pushed, amended, or
force-pushed.

None of this updates the branch or installs anything, since most calls find
nothing to do. A call that starts a run first updates the branch with its base,
as `branch_update` says, then detects the toolchains again.

### 7.3 Choose what to do

Wonka reads the pull request's new trusted comments, and one model call sorts
them into those that ask for something and those that do not. It also reads the
checks on the pull request's latest commit. The first of these that applies is
the reason for a run:

| Situation | The run |
| --- | --- |
| No run has happened | Carries out the plan |
| The plan changed since the last run | Applies the new plan |
| The last run did not finish, the clone has uncommitted work, or a `/wonka apply` came since the last run | Resumes |
| New comments ask for something | Addresses them |
| The merge queue took it out for a conflict or failed checks | Resolves the conflicts if the branch has any, otherwise tests the updated branch and fixes it only if that fails |
| Checks failed on the latest commit | Fixes them, once per commit |
| The branch conflicts with its base | Resolves the conflicts |
| None of these | No run: marks a green draft ready, may merge it, and exits |

- Wonka never waits for checks. Failed checks join whatever run is next, so
  comments and failures that arrive together are handled in one run.
- A job GitHub never started is blocked, not failed: it is no reason for a run,
  and it keeps the commit from being green. A run on the commit's other failed
  checks records the blocked jobs, so one that later runs and fails on the same
  commit is still worked on.
- Review bots review every push, and Wonka pushes in answer, which could go on
  forever. So runs started only by bots are counted, and at the limit bots are
  ignored until a person's comment or a new plan resets the count.

### 7.4 Amend the criteria

Before a run, one model call may amend the plan's acceptance criteria. Wonka
writes the change, not an agent, so the implementation cannot weaken what judges
it.

- It answers comments of people with a trusted role, never bots, and an edit to
  the issue's body.
- The plan's stored hash follows, so an amendment does not count as an edit. A
  plan with `## Amended criteria` is never merged by Wonka.
- A criterion about security is waived by a `drop` answer only when the request
  carried the edited body; on a comment's word alone it stays.
- `criteria_conflicts` in the log lists the criteria kept though the issue or a
  trusted comment contradicts them: refused ones, and those of a change too large
  to make. A new plan clears it.
- When the review fails one of those, the unfinished notice lists it apart from
  the work still to do and suggests `/wonka plan`.

### 7.5 Notice an edited issue

- Planning stores the issue body's hash as `issue_sha256` in the log. A log
  without one takes the body's hash at its next apply, so only later edits reach
  the amendment.
- When the hash differs, the amendment request carries the current body beside
  the comments.
- The body is sent only when the issue's author has a trusted role, since the
  author may edit it. Another author's edit is only marked as seen.
- `issue_sha256` takes the new hash once an open pull request got the amendment.

### 7.6 The baseline

Before changing a clone that does not differ from its base, Wonka runs the full
test suite and each type check. A failure stops the command, so rounds are never
spent on failures the work did not cause.

- Files the checks write are removed afterwards, so they never join the work.

- A pass records a hash of the base branch's files, so later issues on the same
  base skip the run.
- An issue carrying the `wk-base-broken` marker label skips it, since the base
  branch's own failure would only stop the issue.

### 7.7 Resolving conflicts

An agent resolves conflicts one stop at a time: each commit of a rebase, or the
single stop of a merge.

- It only edits files, while Wonka runs every git command. It cannot run commands,
  because the tests run right after the update.
- It is told which side of the markers is which, since a merge orders them the
  opposite way from a rebase, and what each side meant to do. When both cannot
  hold, the base branch's behavior wins.
- Its request carries each conflict with the lines around it. Of a rebase's commit
  it gets only the list of files and its changes to the conflicted ones.
- A file one side deleted and the other changed holds no markers, so it would pass
  the check and come back. Wonka removes these before the agent starts and names
  them, so the agent only carries their changes to where the content moved.
- A stop that still holds markers gets another attempt, up to the rounds limit.
  After the last, the update is aborted and the run fails.

### 7.8 After a conflict is resolved

The tests and review check the merged result, with no implementation agent. When
both pass the branch is pushed; otherwise the rounds start, with the full review,
to fix what the update broke.

- **A narrowed review.** When the work's criteria were all met and the agent wrote
  only to the conflicted files, the review gets the earlier verdicts, the rebase's
  `git range-diff`, and those files' diff. Most of a conflict run's tokens
  otherwise go to reviewing what had not changed.
- A change on the base branch that contradicts the work without touching the same
  lines is left to the tests, and to a later full review.
- **Unfinished work** gets no review and no rounds, since they would only fail again
  on the same unmet criteria. `apply/stuck.py` pushes it when its tests pass after
  the update, and leaves its branch as it was otherwise.
  - The run's outcome, `updated` or `not_updated`, never decides how the work
    stands, so the work stays as stuck as it was and nobody is notified again.
  - The run records the branch and base commits it started from, and `work` tries
    the same two once. A provider outage does not count as a try.
  - A spent daily budget starts no run. A person's push is re-checked before its
    conflicts are resolved.

### 7.9 The rounds

A run is up to a limited number of rounds, each a new conversation. The audit
log and the clone carry the state between them.

1. **Implement.** An agent changes the clone, told why this round runs. One
   that reaches its step or time limit keeps its changes, and a separate model
   call writes its report from the conversation so far.
2. **Test.** The full suite and each type check run. A failure starts the next
   round without a review, since the round fails whatever the review finds. A
   type check's own files, such as `.tsbuildinfo`, are removed after it runs.
3. **Review.** A separate agent, with its own prompt and model and only
   read-only tools, records a verdict on each acceptance criterion. An unmet one
   starts the next round.

The reviewer treats the audit log as a guide to where to look, not as evidence.
Besides the plan's criteria, it always judges:

- the security rules;
- the repository's guidelines and review lessons, when it has them;
- that each change to persisted data has its migration;
- that each new or changed query, or loop over stored rows or external calls,
  stays fast as the data grows, and that models and migrations declare the same
  indexes;
- that the changes add no magic numbers.

The last three may not apply to a diff. The reviewer still records each, as met
with evidence saying why it does not apply.

A criterion with no verdict counts as unmet, so a review cannot pass by saying
nothing.

### 7.10 Stalling and cancelling

These end the rounds early, since more would most likely fail the same way:

- a round that fails without changing any file;
- one criterion unmet in three rounds of a run, not counting a review that
  recorded no verdict;
- a failed round that tries again to change a workflow file.

Once a run, a round that changed no file gets one more round first. It may have
described changes instead of making them, or run out of steps while reading.

Work that has something to show is published as a draft, so a person sees it, as
is a resumed run that does not finish. With nothing to show, the run fails.

Wonka notices a new `/wonka cancel` between rounds and before committing or
pushing. It compares comments with a snapshot taken at the start, which avoids
relying on any clock.

### 7.11 Commit and refactor

Once the tests pass and every criterion is met, a model writes the commit
message, or the pull request's title and description for the first commit. An
answer that breaks the rules for a subject line is replaced by a fixed one, so
bad output cannot block the work.

A refactor agent then gets one attempt at the code the change added:

- It may not change behavior or what a test asserts.
- Its changes are kept only when the tests and review still pass, and otherwise
  discarded, so it never fails the run.
- That review sees the refactor's diff and the earlier verdicts, and looks again
  only at what the refactor touched.
- It does not run when the work only addresses comments, checks, or conflicts.

### 7.12 Re-checking a person's push

Work that stopped unfinished waits on its draft. When a trusted person pushes to
its branch, `apply/recheck.py` judges the new head once, with no agent.

- **When.** The pull request is a draft, the latest run that ended the rounds
  stalled, and its head is not the commit the log records as `head_commit`.
  Every run of Wonka's that pushes records its head, so its own pushes are never
  judged.
- **Who pushed.** It is read from GitHub's activity of the repository, never the
  delivery. A bot's push is not judged.
- **Trust.** The pusher's login, or role, is trusted as a commenter's would be.
  The owner is `OWNER`; an organization's outside collaborators are
  `COLLABORATOR`, and its other accounts with access are `MEMBER`; anyone with
  access to a user's repository is `COLLABORATOR`.
- **The run.** Its trigger is `recheck`, and its one round, of input `recheck`,
  runs the tests and review as the end of a round does. Nothing is committed or
  pushed.
- **Done.** The run is `published`, and the call goes on as one with nothing to
  do, which marks a green draft ready as the draft setting says.
- **Still unfinished.** The run is `stalled` and lists what still fails.
- **Either way** the run records the judged commit as `head_commit`, so the same
  head is judged once. A cancel or a spent daily budget starts no run, so a later
  call judges it.

## 8. Installing packages

### 8.1 Install

Once a run is to start, before the baseline, each toolchain's install command
runs. It does not change the lock file, since installing must not look like work.
Resolving conflicts installs again afterwards, as the update may have brought new
dependencies.

- The default Python and Node installs are skipped while their command, image, and
  the files they read are unchanged since that folder's last successful install,
  and its `.venv` or `node_modules` is still there.
- Those files are `uv.lock`, `pyproject.toml`, and `.python-version`, or
  `package-lock.json` and `package.json`. `install_record.py` keeps their
  fingerprints in the clone's `.git` folder, so a new clone installs again.
- Go and Rust always run, as their modules and crates live in a cache outside the
  clone, and so does a custom install command, which may read any file.

### 8.2 The lock file rule

An install is the one step with a network, and what it fetches is decided by
files an agent, a guideline command, or an update onto the base can change. So
`install_dependencies` first compares the clone with the base branch and the
packages approved for the issue, and raises `LockFileError` before any container
starts.

- **When.** Before every install of `apply`, even one that would be skipped, and
  before each further toolchain's, since the install before it ran code.
  `wonka sandbox --install` is a person's command and is not checked.
- **The base** is the fetched remote branch, read with git and never from the
  working tree.
- **A branch not yet updated onto its base** is also compared with the commit it
  left from, as it may hold packages the base has since replaced. That commit is
  in the remote base's history, so no change on the branch can move it.
- **It fails closed.** A file that is a link, cannot be parsed, or has an
  unexpected shape stops the issue, naming the file. The error cuts and cleans
  names and gives no URL, as one may hold a token.

What the clone's own code downloads during an install, such as from a
`setup.py`, an npm script of the project, or a program `.python-version`
names, is not compared.

### 8.3 What the rule compares

- **Packages.** One is its name, version, source, and hashes, so a reformatted file
  or a new version of the project itself passes. A removed package or hash passes;
  a package that lost every hash does not.
- **Files.** `uv.lock`; `package-lock.json` and `npm-shrinkwrap.json`; `go.mod` with
  `go.sum`, and `go.work`; `Cargo.lock`. Each is read in the toolchain's folder and
  the ones above, where a workspace may have its root. A custom install command is
  checked against all four toolchains' files.
- **What no lock file holds.** The build requirements of the Python projects uv
  builds, and dependencies in `package.json` that name a URL, a git repository, or
  another package, count as packages, since uv and npm fetch them anyway.
- **Settings.** `uv.toml` and `[tool.uv]`, `.npmrc`, and cargo's `config.toml` can
  send an install elsewhere, so they must match the base branch's, except those an
  install does not read.
- **Go's whole graph.** Below Go 1.17, or in a workspace, `go mod download` fetches
  modules `go.mod` does not list, and a removed line can select another version.
  There every change of the requirements counts, a removal too.

### 8.4 How approved packages count

- They count only in the lock file they were approved for, with their version,
  source, and hashes. One approved without a hash counts only as that same entry,
  without one.
- A build requirement counts by its name, range, and source, as on the base branch,
  since nothing pins more of it.
- They add to the packages alone: settings must still be the base branch's.

### 8.5 The checks on new packages

`wonka.dependencies` decides whether packages new to a repository need a person
to accept something about them.

- **Facts in, verdicts out.** `check_packages` does no I/O. It takes each package
  with its registry facts, its reports, why OSV gave none, the exemptions, and the
  time. It returns what each package failed, what of that a person accepted, and
  the reports to list.
- **A missing fact fails**, as does a release date without a time zone or in the
  future.
- **An exemption** accepts one failure, of one check or report, for one exact
  package, its source and hashes included, in one issue. Any failure can be
  accepted, and only by name.
- `Check` holds those names. None has a hyphen, and every report ID has one.
- An exemption given for a vulnerability does not cover the same report once it
  marks malware.

### 8.6 The check for known reports

`known_reports` asks OSV about exact versions.

- **All or nothing.** A result count that differs, a page that cannot be read, or a
  report that cannot be fetched is an error. Then every package fails, and the
  reports OSV gave before still count.
- **A package OSV cannot look up**, as it has no exact version, always fails this
  check, and the others are still asked about.
- **What OSV receives** is ecosystems, package names, and versions, from Wonka's own
  process and never from an agent or the sandbox.
- **What OSV sends is untrusted.** An ID must match a strict pattern before it goes
  into a URL or a message. Redirects are not followed, and answers and the whole
  check have limits. Only a report's IDs, type, and severity are kept, and withdrawn
  ones are dropped.
- **Aliases** are one report, also when only one side names the other, so an
  exemption covers all its IDs. One of them marking malware marks them all.
- **Severity** is the highest that a report's database gives, or else that of its
  CVSS v3 vectors. It is unknown when there is neither, or a vector cannot be read,
  and unknown refuses.

### 8.7 Requesting new packages

A plan may ask for packages under `## Dependencies`. `RESOLVERS` maps a toolchain
to the function that resolves them, and each toolchain Wonka has defaults for has one.

- **The request.** `wonka.plan.dependencies` reads the section strictly, when the
  plan is written and again at each run. Only a plain registry name, or a Go module
  path, with a version range, or for Go an exact version, passes.
- **It refuses** a toolchain with install commands of its own, and any request while `[dependencies]` `new_packages` is `never`. The
  planning prompt says the same, but nothing relies on it.
- **It refuses a registry's name** as a package: `pypi`, `npmjs`, `crates.io` and
  `proxy.golang.org`, compared lowercase with `.`, `_` and `-` runs as one separator.
  Tool names that are real packages, such as `npm` or `pip`, pass.
- **The resolver** gets a reader of the base branch's files, the requests, and an
  empty folder. It returns new texts of the manifest and lock file with the
  registry's facts on each new package, and may change no other file and no setting.
- **A no-op is refused.** `resolve` raises when a folder's requests change none of
  its files, so a run never starts as if it got the package. It checks each folder
  as a whole: a request already met beside one that changes a file passes.
- **What is new** is computed from the two lock files with the readers of the lock
  file rule. Facts that do not cover exactly those packages are an error.

### 8.8 Resolving Python packages

The resolver copies the manifests, lock files, and uv settings of the base branch into
an empty folder beside the clone, never anything from the clone. It runs
`uv add --no-sync --no-build` there, with the image, network, limits, and lack of
credentials of an install. The folder is removed afterwards, also after an error.

- **Nothing is built.** `--no-build` also refuses the repository's own projects. Only
  names and ranges of a strict form follow `--`.
- **A computed version.** uv would build a project whose `dynamic` holds `version`. So
  its copy gets a fixed placeholder version, in the manifest and in `uv.lock`, and both
  are put back before anything is compared. A placeholder that is left is an error.
- **Age.** `--exclude-newer` keeps uv to versions old enough. Locked packages that are
  newer are exempt, since uv would downgrade them.
- **The recorded cutoff** is removed by a second `uv lock`, so the project's own
  `uv lock --check` passes. When the cutoff leaves no answer, uv runs again without it,
  and the age check decides.

### 8.9 Python packages without a wheel

`uv sync --dry-run --no-build` with the new lock file, which installs nothing, says
whether a package has a wheel for the image. One without cannot be locked under
`--no-build`, even when uv knows what it needs.

- `--no-binary-package` lifts that for its name, and a `dependency-metadata` entry
  answers what uv would build it for, so nothing is built.
- For a package the base branch locks, a second entry gives what the lock file says it
  needs, at the locked versions.
- For a new one, the entry says it needs nothing and the package has `needs_build` set.
  Nothing can approve that incomplete list.
- The entries are then removed from the copy and from what uv noted in the lock file,
  and `uv lock --check` must still pass.

### 8.10 Building an accepted package

`settle` allows a build for a `Package.digest` only when a person accepted every check
the package fails, OSV's answer of that same run included.

- It runs apart from the resolving, in an emptied folder, as `uv pip install --no-deps
  --require-hashes --only-binary=:all: --no-binary=<name>`.
- That version and hash alone is built, and a build requirement without a wheel fails.
- Only the metadata it leaves is read, and the list is resolved again with it.

### 8.11 Facts from PyPI

Wonka's own process asks PyPI, as it does OSV, and never takes these facts from the
lock file.

- A package's hash counts as verified only when PyPI lists each pinned file with that
  hash.
- Its date is that of its newest pinned file.
- No answer is an unknown fact, which fails its check.

### 8.12 Resolving Node packages

The resolver copies the manifests, the lock file, and each `.npmrc` the same way as
Python's, and runs `npm install --package-lock-only --ignore-scripts`.

- **Age.** `--before` limits the versions, and npm runs again without it when that
  leaves no answer. Locked packages newer than the limit are kept.
- **The lock file's version** is kept with `--lockfile-version`.
- **An `.npmrc` may hold a token.** Wonka passes the file on but no variable it names,
  and shows or logs nothing npm prints. An error holds only npm's code and the names
  and ranges of conflicting peers, each of a strict form.

### 8.13 Facts from the npm registry

- A version's manifest gives its hashes, address, and scripts. Only the whole package's
  document, up to 128 MiB, gives the time of each version, and only those times are kept
  as it is read.
- A SHA-1 alone verifies nothing.
- Packages whose address is elsewhere are not named to the registry.
- **Whether a package runs code** joins the lock file's `hasInstallScript` with the
  manifest: its install scripts, or a `binding.gyp`, which npm builds without one. Either
  "yes" counts, and only two "no"s mean no.
- The manifest is the publisher's own word, which nothing compares with the archive.

### 8.14 Resolving Go modules

The resolver copies `go.mod`, `go.sum`, and the `go.mod` of each local replacement. It
runs `go get -d`, `go mod download all`, and `go list -deps` on every package of the
requested modules.

- **Missing needs.** What those packages need and `go.mod` lacks is added by another
  round. Otherwise the offline tests would change `go.mod` once an agent imports such a
  package.
- **The environment** is set by `env` in the command, over any of the image: the public
  proxy without `direct`, the public checksum database with no module exempt, no version
  control, and `GOTOOLCHAIN=local`.
- `GOENV=off` drops Go's own settings file, and a project has no file that sets these.

### 8.15 Facts about Go modules

- **Hashes** do not rest on what `go` verified. Wonka reads each module's record from
  `sum.golang.org` itself and compares its hashes with those of `go.sum`. It does so over
  HTTPS, without checking the log's signature.
- **Age** comes from that log too, which numbers versions in the order it first saw them.
- `index.golang.org` names versions the proxy first saw at a given time, but cannot be
  asked for one module. The log's numbers of a few tell where `min_age_days` begins, and a
  search by days dates a version after it.
- **A retracted version** is one in a `retract` line of the `go.mod` of the module's newest
  version.

### 8.16 Resolving Rust crates

The resolver copies `Cargo.lock` and the manifests of the folder, its workspace's
packages, and each local dependency. cargo refuses a package without code, so each gets
empty files at the places its manifest names.

1. `cargo add --package=<name>` adds each request.
2. `cargo update --workspace` updates the lock file.
3. `cargo update --precise` replaces a requested crate that is too new.

None of these compiles anything. A workspace's member patterns need the names of folders,
so the reader of a commit answers a path that ends in `/` with the folders in it.

### 8.17 cargo's settings while resolving

- cargo's configuration can name programs to run, logins, and other sources. Only the
  addresses of other registries are passed on, in a file Wonka writes. What would change
  where crates come from is an error.
- `CARGO_HOME` is a fresh folder of the container, not the shared one.
- `RUSTUP_AUTO_INSTALL=0` and the image's own toolchain keep rustup from fetching another.
- What cargo prints may hold a login from an address, so it is not logged, and an error
  holds only reasons of a strict form.

### 8.18 Facts from crates.io

- They come from its index, which gives a version's date, SHA-256, and whether it is
  yanked, and from its archives. Neither host limits requests.
- A checksum counts as verified only when the lock file, the index, and the archive itself
  agree.
- **Whether a crate runs code** is read in that verified archive, in memory and with limits
  on its size: a `build.rs` or `package.build`, or `proc-macro` in `[lib]`. An archive that
  cannot be read leaves it unknown.

### 8.19 Approving new packages

- **Without a person.** With `new_packages` as `auto`, `settle` approves a list in
  which nothing fails that a person has not accepted, and goes on in the same run.
  It needs OSV's answer from that same moment. The approval ends when the operator
  sets `ask`.
- **By a person.** `/wonka allow` counts only if the comment was created after the
  status comment showed the current list in full, both by GitHub's clock, and names
  only failures shown there. A list that does not fit in a comment is never marked
  as shown.
- **A rerun while waiting** asks OSV again but resolves again only when the requests
  or the base files changed, a registry had not answered, or a person accepted a
  build. The same packages keep their approval; any other list
  has none.
- **What is shown** comes from registries, OSV, and the plan, so each value is in a
  code span it cannot leave, and no description or advisory is kept.
- **The pull request** lists the packages between two hidden markers, and a later
  exemption rewrites that part.

### 8.20 Installing approved packages

1. `apply.dependencies.settle` runs before any install, and while the issue waits
   before any model call.
2. The baseline tests the base branch's packages.
3. `write` puts the approved files in the clone.
4. `install`, the one way `apply` installs, fetches them.

`install` asks OSV about the approved packages before each install, and not at all
without any. A failure nobody accepted takes the approval back and stops the issue.
No answer only suspends it, until OSV answers or a person accepts `no_osv`.

### 8.21 What the log keeps of packages

- `dependencies` holds the list with its facts and reports, the digests of the base
  files it came from and of the resolved files, the place of its approval in
  `decisions`, and since when the status comment shows it with which failures.
- The resolved texts are in `dependencies.json` beside the clone. One that does not
  match its digest is resolved again.
- `decisions` keeps every accepted `/wonka allow` and every approval without a
  person: who, or nobody, when, the list, and the exemptions.
- `decisions` outlasts a new plan, so exemptions do, while the approval goes with
  the work a new plan replaces.

## 9. Publishing and merging

### 9.1 Publish

- A push that only adds commits is a plain one. A push after rewriting history is
  forced only if the remote is still at the commit Wonka last saw, so someone
  else's push is never overwritten.
- The first push opens the pull request, and a pull request replacing an earlier
  one closes it.
- The description of work that stopped unfinished holds a notice, between
  `<!-- wonka:unfinished -->` markers, of what still fails at the commit it
  judged. Each later run that pushes, and each re-check, replaces it: with what
  still fails, or with the commit at which every criterion is met.

### 9.2 Keep earlier verdicts

A round in a run where no agent changed a file still runs the tests, but does not
repeat the review that passed the same plan.

- It keeps those verdicts when the files match what that review saw, and otherwise
  reviews only the difference, such as what a rebase brought.
- A changed plan, a failed review, or a difference too long to show gets the full
  review.
- Merging treats kept verdicts as the review they came from, since the files and
  plan are the ones it judged.

### 9.3 Answer comments

After addressing comments, one model call answers each comment.

- A file thread gets one reply, to its newest comment, however many new comments
  it has. The others share one conversation comment.
- When the run pushed no new commit, every reply counts as declined and none may
  open with `**Done.**`.
- Every reply carries a hidden marker, so Wonka never reads it back as a comment.
- Threads are then resolved as configured. A reply that fails is printed and the
  run goes on.

### 9.4 Drafts

By default a pull request stays a draft until its checks pass. The other draft
settings leave its state alone.

- Green is never judged in the call that pushed, since CI may not have registered
  its checks yet. A token that cannot see checks never sees them pass.
- A commit with no checks is judged from the run's log, by the rules in
  the user guide.
- Wonka compares the pull request's state with the one it last gave it, so a
  person's change is noticed and respected from then on.
- The first time it marks a draft ready, Wonka folds its commits into one, unless
  that is turned off or someone else wrote one of them. It does not wait for new
  checks, since the files are the ones that passed; a clone whose files differ is
  not folded.

### 9.5 Merging

- Merging, when configured, needs the default draft setting. It happens on a later
  call that finds the pull request ready and green, under the conditions the user
  guide lists.
- `yolo` mode, set with `[github] auto_merge = "yolo"` or `wonka work --yolo`,
  bypasses the size limits and the `## For a person` restrictions.
- The merge is pinned to the commit whose checks passed, so GitHub refuses it once
  the branch has moved. A refusal is remembered, and no later call tries again.
- It waits while the base branch's latest commit has a failed check, or its checks
  cannot be read. That is judged from the commit, never from the marker issue,
  which only spares its issue the baseline.
- That wait is not remembered as a refusal, so a later call merges once the base
  branch is green.

### 9.6 Merge queues

A base branch whose ruleset requires a merge queue cannot be merged into directly.
Wonka asks GitHub whether it has one, and if so adds the pull request, pinned to
the checked head. A host that cannot say gets the direct merge.

- Joining is not merging: the queue checks the pull request merged into the latest
  base branch, and may take it out again.
- The log keeps the heads queued and each removal. While it says queued, a call
  reads the queue entry before touching the clone, and ends there if it still
  waits.
- A merge is noticed, as any outside merge, by the pull request's state.

What follows a removal depends on its cause:

| Cause | What Wonka does |
| --- | --- |
| A person | Leaves it out |
| A conflict or failed checks | Starts a run, which first tests the updated branch with no agent |
| Anything else | Queues the same head again, at most twice per head |

## 10. Lessons

Each repository has implementation lessons and review lessons, kept in the
store, outside the clone. Agents that write code read both, and the
review agent reads the review lessons.

### 10.1 Learning

After a run publishes, one model call per kind looks at that run and the unpublished
runs before it, because a run whose rounds ran out shows what blocked it but not what
fixed it.

- Failed rounds and checks teach implementation lessons; people's comments teach review
  lessons, and bots' teach nothing.
- Only well-formed lines that say something new are kept, and the store reads and appends
  them in one step, so concurrent runs lose nothing.
- Work that stopped unfinished is learned from only once a person merges it, since until
  then no one knows whether it was any good.

### 10.2 Compiling

A full kind has its older lessons rewritten into fewer by one model call. The store
accepts the result only if the lessons have not changed meanwhile, and archives the
ones it replaced in the same step.

## 11. Working on many issues

`work` keeps no state of its own: what each issue needs comes from its log in
the store, so a call can be repeated at any time. A failed issue or repository
does not stop the others, unless the forge is unavailable: `work/tally.py` counts the
issues in a row that met an `UnavailableError`, and stops the pass.

### 11.1 Choosing issues

- Listed repositories are read one by one. An organisation is read with one search,
  which is capped and lags a new label by a few minutes, so later issues wait for a
  later call.
- The label is the only filter, so only people who can label issues decide what
  Wonka works on. It is read again right before each step, so an issue whose label
  was taken off meanwhile is skipped.
- An issue waits while a blocker is open, and when the open pull request limit is
  reached. Blockers are read only for issues GitHub says have some.

### 11.2 One issue's action

Holding the issue's lock throughout, `work` carries out new commands, decides the
next action from the log, and shows the outcome on the issue. It plans an issue
that has no plan, and otherwise runs `apply`. Three situations stop it first:

- a cancelled issue;
- a plan that is not to be carried out;
- work that stopped unfinished, which only a person's new comment resumes, so bots
  and CI spend nothing. A trusted person's push is only re-checked, as
  [Re-checking a person's push](#712-re-checking-a-persons-push) says, and a
  conflict only resolved, as
  [After a conflict is resolved](#78-after-a-conflict-is-resolved) says.

### 11.3 Parallel issues

- `work --workers N` takes each issue's action on one of `N` worker threads. `N` is 1
  by default, or in `yolo` mode the host's CPU count capped at 4.
- The open pull request limit is one reservation shared by the threads. An issue
  without an open pull request reserves a place before its action starts and gives
  it back when it ends, so together they never pass the limit.
- The reservation lives in the command's process, so a `work` pass and a `serve` step
  check the limit separately. The issue's lock is what keeps the two from acting on
  one issue at once.
- In `yolo` mode, `max_open_pull_requests` is ignored and green pull requests of any
  size are squash-merged.

### 11.4 Which repository an issue changes

It is chosen once, when the issue's log starts, and kept, so changing labels later
cannot move work a clone, branch, or pull request already holds. A branch in another
repository than its issue's is named after the issue's repository, so it never
collides with that repository's own branches.

### 11.5 Split issues

The parent's stored plan records a split's pieces and the issue filed for each.

- Each piece's heading is renamed after its issue as soon as the issue exists, so a
  call that was interrupted files only the rest.
- A piece becomes a sub-issue only after its blocked-by links are in place, so it
  never starts before the pieces it waits for. A filed piece missing from GitHub's
  list is linked again.
- A sub-issue is recognised by the parent the store records for it, which Wonka
  sets as it files the piece, and by that parent's plan naming it, never by its
  own text, which anyone could write. So a person still decides what Wonka works on by
  labelling the parent.
- The label check follows a sub-issue to its parent and ignores the sub-issue's own
  label, so taking the label off the parent stops its sub-issues.
- The parent's status reads each sub-issue's state from GitHub and its pull request
  from the sub-issue's own log.
- `/wonka plan` is refused on a parent once a piece is filed, since a new plan would
  leave the filed sub-issues without a parent plan naming them.

### 11.6 A split's branches

They are named after the parent, so one split reads as one change across
repositories (`branch_naming` in `targets.py`).

- A sub-issue's branch always names the parent's repository, even in that
  repository, so it never reads as the parent's own branch there.
- Pieces sharing a repository carry their number among them, in the `## Split`'s
  order, before the slug, so a slug ending in a number is not read as one.
- `branch_issue` reads such a branch as the parent, and the parent's stored plan then
  gives the sub-issue. A parent that filed nothing in that repository keeps the
  branch as its own.
- Webhooks, the open pull request limit, and `clean` therefore count each pull
  request against its own sub-issue.
- A sub-issue's pull request is written from its own plan. `apply/split_links.py`
  rewrites any closing keyword for the parent as `Part of <parent>` and lists the
  pull requests its siblings' logs record.

### 11.7 Budgets

- A run checks its repository's daily token budget at every round boundary, once it
  has saved what the issue used so far. A final round can therefore overshoot it.
- At the limit, a repository starts no new step that day, and a running step ends at
  its next round boundary with the `BUDGET` outcome.
- The first call after midnight UTC goes on without a command.

### 11.8 A new plan after unfinished work

- `/wonka plan` gives the planner the old plan and what stopped it, so the new plan
  avoids it, and starts the work on a fresh branch.
- The log keeps the earlier work's fields under `superseded_work` until the new pull
  request closes its pull request.
- A new plan with nothing to code keeps the open pull request, or takes the
  superseded work back, so no open pull request of Wonka's goes unread.

### 11.9 Status on the issue

- One comment per issue is edited in place, and labels follow the situation.
- Since editing notifies no one, a situation that needs a person also posts a new
  comment linking to the status comment, once for each thing asked, unless the
  status comment was just posted on the issue.
- On a pull request that notice repeats what to do, since the status comment is not
  there.
- The labels Wonka put on are recorded, so only a change costs requests and the
  issue's labels are never read.
- A failed write is printed and the work goes on.

The log's `waiting` field records why an issue waits for a person: its situation,
the status comment's phase and next step, and `since`, when `work` first left it
there.

- It is set in exactly the situations that put the `stuck` label on, even when
  GitHub refuses the label, and is null in any other.
- `since` stays while the situation stays; another waiting situation starts it again.

### 11.10 Failures

- A failure concerning one issue, such as a git error, a failing baseline, or a model
  timeout, moves on to the next issue.
- Model errors such as a rejected key would fail every issue, so they start no
  further issue, let the ones already running end, and stop the command.

## 12. Webhooks

`serve` is a small standard-library HTTP server with one routing thread, a
queue, and a few worker threads. Only one `serve` may use a workspace.

### 12.1 Receiving a delivery

GitHub drops a delivery it waits more than ten seconds for, so the request
thread calls neither GitHub nor the database:

1. It answers 413, with the body unread, unless `Content-Length` gives a
   length of at most 25 MiB, GitHub's largest payload. The signature covers the
   body, so this comes before Wonka knows who sent it.
2. It checks the signature before parsing anything, and answers 401 when it is
   missing or wrong.
3. It parses the JSON, and answers 400 when it cannot.
4. It stores the delivery, answers 202, and hands it to the routing thread.

A connection that sends nothing for 30 seconds is closed.

### 12.2 Stored deliveries

- Each delivery is one file in `serve_deliveries/pending/` under the workspace
  root, written, synced, and renamed into place before the 202.
- Its name is a received-order number and the `X-GitHub-Delivery` id. An id
  that is not a GUID is replaced by its hash, so a header never names a path.
- Its file is removed when its last action finishes, or after routing when it
  queued none. Its id joins the last thousand in `completed.json`.
- A delivery whose id is stored or finished starts nothing.
- At start, `serve` routes the stored deliveries in order before it listens,
  so an action a crash cut short starts again and resumes from the issue's log.

### 12.3 Routing

The routing thread takes deliveries one at a time, in the order they came, and
works out which issues each concerns from as little of the payload as it can:
a label, a comment, a pull request's branch, a finished check or status, a
closed pull request, a person's push to a pull request, or a push to the base
branch.

- **Sub-issues.** One Wonka filed counts as labelled.
  - Its deliveries also queue its parent, so the parent's status follows.
    Comments are left out, as a cancel in one would apply to the parent too,
    and so are closed pull requests.
  - One that is added starts. One that closes queues its parent and the pieces
    its plan says wait for it.
- **Closed pull requests.** One from a branch under the prefix queues that
  branch's issue alone, and `apply` records the ending, as
  [Pull request endings](#133-pull-request-endings) says. A step that stops before `apply`
  leaves it to the next `work` pass.
- **Pushes to a pull request.** A `synchronize` a person's account sent, to a
  branch under the prefix, queues that branch's issue alone. The action reads who
  pushed from GitHub and decides whether to re-check.
- **Failures.** A failure is printed and never stops the thread.
  - A `GitError` is retried with a doubling delay a fixed number of times, then
    the delivery is dropped. Any other failure drops it at once.
  - A base-branch delivery is retried when its checks cannot be read, but not
    when its report fails, since part of it would be written twice.

### 12.4 Checks on the base branch

A completed check suite or final commit status on the base branch concerns no
issue, so it never reaches the queue.

- `serve/base.py` reads the branch's latest commit and its checks from GitHub,
  and writes the marker issue, listing each failing check with its run and the
  pull request GitHub associates with the commit.
- The commit in the payload decides nothing, so a suite for an older commit
  changes nothing, and neither does a commit without checks.
- No model runs and no CI log is read.

### 12.5 Pull request state

Before routing, `serve/conditions.py` reads what a check, status, review, or
pull request delivery says of a pull request on a branch under the prefix. The
store keeps it only for an issue whose log records that pull request.

- Checks are passing, failing, or pending; review approved, changes
  requested, or none; mergeability clean, conflict, or unknown.
- A delivery tells of one check, so a passing one never clears a failing one;
  a check that starts again, or a new head, does.
- `wonka clean` replaces the state with what GitHub answers for each open pull
  request.

### 12.6 The queue

- It holds each issue once, so a burst of comments starts one action. An issue
  that arrives while its action runs gets exactly one more.
- No issue runs twice at once. Each action is one issue of `work`, and a
  failure is printed, so the server goes on.
- A cancel jumps the queue: it removes the issue's waiting action and
  acknowledges the hold, without starting a run. The deliveries that waited on
  the action wait on the acknowledgement instead. A running action notices the
  cancel by itself.
- Issues that change one repository share its lessons and baseline. Each lesson
  write is atomic, and a baseline another issue saved meanwhile only runs the
  tests again.
- The pull request limit is checked when an action starts, so actions that
  start together may overshoot it.

### 12.7 Shutdown

- On `SIGTERM` or `SIGINT`, new deliveries get 503 and store nothing, the
  routing thread stops, and workers take no new action.
- `serve` waits up to `[serve]` `shutdown_seconds` for the running actions,
  then exits 0. One still running is abandoned, and its deliveries stay stored.
- `wonka-serve.service` sets `KillMode=mixed`, so systemd's `SIGTERM` reaches
  only `serve`, not the sandbox and tools its actions run.
- When a newer Wonka has changed the database's schema, `serve` shuts down the
  same way but exits 1, so systemd starts it again on the new version, which
  routes the stored deliveries.

### 12.8 Liveness

- `GET /healthz` answers 200 only while the routing thread and every worker
  thread are alive and `serve` is not shutting down, and 503 otherwise. Any
  other `GET` path gets 404.
- It exists because a dead thread would leave the server answering 202 while
  nothing is routed or taken.
- The units in `deploy/` restart `serve` only when it exits, so acting on a 503
  is left to whatever watches `/healthz`.

## 13. Supporting commands

### 13.1 `status`

- It reads only local logs, and never builds a GitHub client or a model, so it works
  offline.
- It starts no sandbox work, and leaves [leftover containers](#163-containers) to `clean`.
- An unreadable log is named on its line and does not stop the others.
- Its token columns come from the same counter the budget checks use, so both report
  one number for each issue.
- `--history` reads only the `history` rows of one repository, never a log, so it
  lists issues whose log retention deleted.

### 13.2 The command line

- `cli.py` turns a leading short flag, such as `-p`, into its command's name
  before argparse parses, and refuses a command or a second short flag right
  after it, naming both.
- Each short flag is also a `completion.CommandFlag` on the top-level parser, so the
  completion scripts lead from it to its command's node. It refuses to run
  anywhere but first.
- `wonka --help` lists every command but those in `HIDDEN`; a hidden command keeps
  its parser, its own help, and its completion.

### 13.3 Pull request endings

`apply/ending.py`'s `record_ending` is the one way an issue's pull request is
recorded merged or closed, always under the issue's hold. It imports no model SDK,
and reads the state from GitHub.

- **Merged.** It is recorded with its merged profile once its unfinished work is
  learned from, or not at all, so a later call tries again. The issue is closed when
  GitHub left it open, once per merge.
- **Closed.** It is recorded once and read again, since a reopen returns the issue to
  `pr_open`.
- **Open.** Nothing changes.
- **History.** The issue's history rows are written as the ending is recorded, after
  the merge's lessons. A failure there is logged with the issue's URL and never
  undoes the ending.
- **Wonka's own merge** records its status and profile as it merges, then learns and
  writes the rows through `record_merge` in the same call.

### 13.4 Who records an ending

The callers are `apply`'s first check, which covers `serve`'s step for a closed pull
request; each `work` pass; and `clean`, as a last resort.

- A `work` pass first reads the issues whose log records a pull request but no
  ending. It lists the open pull requests of each repository once, and records the
  ending of those no longer listed.
- A pull request still open costs no other call, and an issue a step holds is left to
  that step or the next pass.
- `clean` and a `work` pass do not move the log's `updated_at`: noticing an ending is
  no progress on the issue.

### 13.5 `clean`

- It records an issue as finished only when GitHub says its pull request is merged or
  closed, holding the issue's lock throughout, so a lookup failure never deletes
  anything.
- It first clears the sandbox's [leftover containers](#163-containers).
- A merge whose lessons fail keeps the clone, so the next call can try again.

### 13.6 Retention

`clean/retention.py` decides what of a finished issue is due under `[retention]`
and deletes it, and nothing else does.

- **What is due.** `expiry` reads only a finished issue's log and when it finished. An
  unfinished issue has nothing due, whatever its age.
- **The order.** `expire` runs under the caller's hold, and deletes the issue's folder
  before its records, so a folder that cannot be deleted keeps the records that let
  `clean` find it again.
- **History stays.** Its rows were written as the ending was recorded, so
  `status --history` keeps them.
- **Shared caches** go once the repository's folder holds nothing else and no other
  held, unfinished issue runs its code, of whichever repository, as that issue's step
  may be about to install. `expire` checks both the issue's own repository and the one
  whose code it ran.
- **As a step ends.** `apply` and `work`'s step call `finish` last, still holding the
  issue, once the status comment is posted, so nothing reads the log after it is
  forgotten.
- **In `clean`.** It reads the log again under the hold, then forgets lessons and
  database copies, and sweeps caches left without clones.
- **Lessons turned off.** `lessons = false` is read in `Lessons.section`, the one place
  lessons reach a prompt, and at the start of `learn` and `learn_merged`.

### 13.7 `setup`

It is the guided first run, with menus on a terminal and plain questions otherwise.
It changes settings one line at a time, keeping every other line and comment, and
validates the result before replacing the file. Keys never reach standard output.

### 13.8 `doctor`

- It runs independent checks, collecting every failure rather than stopping at the
  first, config problems included.
- It redacts the credentials Wonka can recognize from everything it prints.
- A model check offers a tool without forcing it, as the agents do, and passes only
  when the model calls it.
- Writes are judged without writing. Whether issues, sub-issues, and blocked-by links
  can be created comes from the repository's settings and the role GitHub shows for a
  user's token, or the permissions of an App's installation token.

## 14. Agents and tools

An agent is a model with a role, a prompt, and a set of tools. Its progress and
usage are saved after each step, even when it ends with an error.

### 14.1 What each agent may use

| Agent | Tools |
| --- | --- |
| Planning | Read |
| Review | Read, record verdicts |
| Rebase | Read, edit files |
| Refactor | Read, edit files, run commands |
| Implementation | Read, edit files, run commands, ask for a `bug` or `question` issue |

The small tasks, such as triage, plan amendments, commit messages, and replies,
are single model calls with no tools.

### 14.2 Limits

- Each role has a step limit, and each agent a time limit, which also stops a model
  that keeps answering and a server that only keeps the connection alive.
- Both end the same way, and the conversation so far is kept for a report.
- Agents are told their limit, so they can save their last turns for their checks and
  report.
- A tool call is not interrupted: commands have their own timeout.
- An answer that ended at the model's output limit is rejected before any tool call in
  it runs. It is what a model that loops leaves, and may otherwise read as the agent's
  final answer.

### 14.3 Tool calls

- The calls a model asks for in one turn run one after another, in the order it listed
  them. They share one clone, so each must see what the one before it did.
- What one call returns is limited, and every cut says so, so a large file or a verbose
  test run cannot fill an agent's context.
- A call that is refused or fails returns a message instead of raising, so one wrong
  path does not end the run.

### 14.4 Clearing old results

Every model request resends the whole conversation. Once a request passes about
80,000 tokens, the oldest tool results are replaced with a note that they can be
fetched again, until it is back under about 30,000.

- The last four results, any the model has not seen yet, and short ones, such as a
  recorded verdict, stay whole. Tool calls keep their arguments.
- Clearing comes in rare batches, not one result a turn, because a provider's prompt
  cache only reuses an unchanged start of the request.
- Only the requests change: the conversation an agent leaves for a report keeps every
  result.

## 15. Security boundaries

Wonka merges a pull request without a person only when configured to, or in `yolo`
mode, on the conditions the user guide lists.

### 15.1 Prompts

Prompts are packaged files. A user may replace them from their own folder, but never
from a cloned repository, and the security rules before every prompt can never be
replaced.

Those rules take precedence over all other text. Code an agent plans, writes, or runs
must not touch credentials or the environment as a whole, read or write outside the
repository, delete in bulk, or weaken tests and CI, and a plan step does not lift a
rule. The rules steer the models; the tools do not enforce them, which is why the
limits below exist.

### 15.2 Untrusted text

Every piece of text Wonka did not write reaches a model inside one of a fixed set of
tags. Any such tag inside the text is escaped, so the text can neither close its fence
nor forge another one, such as a maintainer's comment. That covers issues, comments, CI
output, plans, reports, the audit log, lessons, and repository files.

- **Guidelines** are the repository's own files. They are read only from fixed paths and
  steer only how code, tests, documentation, and commit messages are written.
- **Lessons** outlive their issue and reach every later issue of the repository. They are
  learned only from trusted people's comments and Wonka's own log, and may not concern
  credentials, the environment, the network, CI workflows, Wonka's tools, or its
  security rules.
- Lessons live in the store, outside the clone, so no agent can write them, and
  `wonka status --lessons` shows them.

### 15.3 Repository files read on the host

These are the guidelines, skills, pull request and issue templates, conflicted files,
the files that pick a toolchain's image version and Node's scripts, and those an
install's fingerprint hashes.

- They are opened one name at a time below the clone, without following a link.
- A link anywhere on the way skips the file, even one that stays inside the clone or is
  swapped in while it is opened.
- A Node folder whose `package.json` is skipped this way is an error.
- An issue template over 64 KiB counts as missing.

### 15.4 The repository's settings

`.wonka.yaml` is the one file that changes how Wonka acts.

- It is read only from the default branch's commit as fetched, through git, so a pull
  request cannot change the settings that merge it.
- A link, or a file over 64 KiB, is refused unread, and it is parsed with YAML's safe
  loader. A file with any error applies not at all.
- An anchor or alias is refused before it expands, as a few nested ones make a small
  file fill the host's memory. An error quotes a bounded part of the file.
- It may set only how Wonka treats the repository's code. What spends the operator's
  money or time, decides whom Wonka trusts, or names the operator's paths and
  credentials is an error there.
- `auto_merge` may only be lowered, and roles only pick among the operator's profiles.
- An image, which decides what Podman pulls and runs, must match a pattern the operator
  allows, checked again once the folder's version is filled in.

### 15.5 Agents' file access

- No agent has network, git, deployment, package-installation, or arbitrary filesystem
  tools.
- File paths must resolve within the clone. Path traversal, links that lead outside it,
  and excluded files such as `.env`, `.git`, and `.venv` are refused.
- Templates such as `.env.example` hold names, not values, so agents may use them.
- The editing tools refuse CI workflow files, the paths under `.github/workflows` that
  `git/protected.py` defines, and any path that is, or is inside, a submodule.
- `git/submodules.py` reads the submodules' paths from the index, not from
  `.gitmodules`, which can be missing or wrong. The requests of the agents that plan,
  edit, or review list them as read-only and not checked out.
- In a Rust folder, the tools also hide the `target` folder beside its `Cargo.lock`,
  which holds what cargo builds. One elsewhere stays visible, since the name is common in
  other languages.

### 15.6 Agents' commands

Agents may run each toolchain's test, lint, and type check commands, in the folder the
agent names, plus whatever the repository's section adds:

| Toolchain | Commands |
| --- | --- |
| Python | pytest, and Ruff, limited to checking and formatting paths inside the folder |
| Go | `go test ./...` |
| Rust | `cargo test --workspace --locked`, with any extra arguments |
| Node | `npm test` and `npm run lint`, when `package.json` defines them, and the folder's type check, when it has a `tsconfig.json` |

- A Go, Rust, or Node command runs as written, so `npm install`, `npx` other than the
  type check, `cargo install`, `cargo run`, and other scripts are refused. So is a folder without a toolchain.
- Commands never start a shell. Wonka itself carries out the syntax agents write most:
  joining with `&&`, and keeping the last or first lines of the output. Anything else is
  refused.
- Every joined command must be permitted on its own, and all are checked before the first
  runs.
- A toolchain command may change only files that differ from the last commit. Wonka puts
  back any other file it changed, deletes any it created, and tells the agent which.

### 15.7 Commands from guidelines and skills

- Agents may also run a command the guidelines write as code, except `git` and `gh`, at
  the root in the root toolchain's environment.
- A skill's `allowed-tools` permits commands with the same limits. `Bash(<command>)`
  permits that command, and `Bash(<prefix>:*)` any whose words start with the prefix's
  and that has no shell syntax. Other entries permit nothing.
- Both are read before the agent starts and never through a link, so an agent cannot
  permit a command by editing them in the same round.
- These commands keep their changes, since one may update a lock file or generate code.
  Locked dependencies stay as they are.

### 15.8 Issues an agent opens

The implementation agent's `open_issue` tool only records an issue in the run's log.

- Wonka opens it after the rounds, on the clone's own repository, with the credentials
  redacted from its body. A run opens a limited number, and links an open issue of the
  same title instead of opening another.
- The label that makes Wonka work an issue is added only to a bug, and only with the
  operator's `[apply]` `work_filed_bugs`, which a repository cannot set.
- A filed issue's body ends with a marker. A bug filed while working on a marked issue, or
  when that issue cannot be read, never gets the label, so text in a plan or comment
  starts at most one further issue.

### 15.9 Webhook payloads

A signed payload is still untrusted, and so is a stored delivery read back after a
restart.

- It only chooses which issues get an action, which comment to read back from GitHub to
  recognise a cancel, and the checks, review, and mergeability recorded for a pull
  request in the store. Whether a person sent a push only chooses its issue: the
  action reads the pusher from GitHub.
- Of those states, only enum values parsed from known fields are kept, dated when `serve`
  learned them.
- The action reads everything else from GitHub, so a delivery cannot put text in front of
  a model.
- A branch named after another repository's issue chooses it only when that issue's log
  already records the branch's repository, so a branch anyone with push access creates
  cannot lead Wonka to an issue it never took.
- `GET /healthz` needs no signature. Its empty answer says only whether the threads run.

### 15.10 Releasing to PyPI

- One job builds the package and separate jobs only upload that same artifact, so PyPI
  gets exactly the files TestPyPI got.
- Only the publishing jobs may authenticate to PyPI, and they run no code from the
  repository. No token stays in the build's git config.
- CI also builds and runs the package from the wheel alone on every pull request, so a
  file missing from it, such as a prompt, fails before a release.

### 15.11 Releasing the container image

- `publish-images` follows PyPI and is the only job that may write packages.
- It builds `dockerfiles/wonka.Dockerfile` with only `dist/` as its context, from the
  wheel the build job uploaded, so the image runs exactly the files PyPI got.
- It fails before logging in when `wonka --version` in the image does not print the tag's
  version, then pushes the version and `latest` tags.
- CI builds the same image from a fresh wheel on every pull request and runs `wonka`,
  `git`, `gh`, `uv`, and `podman` in it, with no login and no push.

## 16. Code under test

The tool limits bound the agents, not the repository's code. Tests, dependency
installs, and the guidelines' and skills' commands run the clone's code, always in a
container, never on the host. Every such process starts in `environment.py`, which
hands the toolchain's image and folder to the `sandbox` package.

### 16.1 Toolchain detection

- `toolchain.py` looks for `uv.lock`, `go.mod`, `Cargo.lock`, or `package-lock.json` in
  the clone's root and each top-level folder git does not ignore, or in the folders
  `[repositories."<owner>/<repository>"]` lists.
- Each folder with one gets a toolchain: its image and its install, test, lint, and type
  check commands, run in that folder.
- A clone with no toolchain, or none with tests, stops the command before any model call.
- `apply` detects them again before each round's tests and installs a folder whose lock
  file the round added.
- GitHub's language count serves only a warning in `doctor` and planning.

### 16.2 Images

- The root's `[repositories]` `image` wins over the `[toolchains.<name>]` keys of the
  config file, which win over the shipped ones.
- The run log records the image of every step.
- `wonka clean` pulls each local tag of a configured or shipped image's repository again,
  since Podman keeps the copy of a tag it pulled first.

An image's `{version}` becomes the version the folder's files declare, or else
`default_version`:

| Toolchain | Where the version is read |
| --- | --- |
| Go | `go.mod` |
| Rust | The `channel` of `rust-toolchain.toml` or `rust-toolchain` |
| Node | `.nvmrc`, `.node-version`, or `engines.node` |
| Python | Nowhere |

### 16.3 Containers

- Each process runs in its own disposable `podman run` container, working in the
  toolchain's folder.
- The clone is mounted writable at its host path, with `.git` read-only. A person's
  `wonka sandbox` session without `--write` or `--install` gets an overlay whose writes
  are lost.
- Only a short allowlist of environment variables is passed, so no proxy setting either.
- It runs with `--cap-drop=all`, `--security-opt=no-new-privileges`, and
  `--userns=keep-id`, so every process runs as the host user's uid, never as root, and
  the files the clone's own git writes later stay that user's too.
- Every container carries the label `io.wonka.issue=<owner>/<repository>/<number>`. One is
  leftover, and removed, once no process holds its issue, so a killed run or a reboot
  leaves nothing behind.

### 16.4 The runtime

Podman's default OCI runtime shares the host's kernel, and `--userns=keep-id` maps the
container's user to Wonka's. An escape through either therefore lands as the user that
holds the GitHub App key and the model keys.

- `[sandbox]` `runtime`, such as `runsc` for gVisor, makes podman run every container
  under that runtime.
- `doctor` asks `podman info` for it, then probes the image under it.
- Wonka keeps `--userns=keep-id` rather than running the code as a separate unprivileged
  user: the container's processes must write the clone that Wonka's git, running as the
  operator, clones, commits, and pushes, so another uid would re-own those files and break
  the operator's commits; a separate uid would also need a subordinate-uid range plus
  re-owning the whole workspace, which breaks the container-image deployment that mounts
  it. `[sandbox]` `runtime` is the escape boundary instead.

### 16.5 Mounted folders

- A clone sits in its repository's folder and a cache in the workspace, and Wonka
  refuses to start the container when a folder on the way down to one is a link.
- No container can change that path, since only the clones and caches are mounted and a
  clone's `.git` is itself a mount, so the check cannot be raced.
- A link below a mount, such as one an install leaves in a cache, resolves inside the
  container, never on the host.

### 16.6 Network

There is none, except for the dependency install, which reaches the internet through
pasta. Neither the gateway nor Podman's guest address is mapped to the host, so neither
reaches the host's services, though another address of a host with several interfaces
still does.

### 16.7 Resource limits

- A container is limited to 4 GB of memory.
- It gets the host's CPUs divided by `--workers` for `work`, or by `[serve]` `workers` for
  `serve`, and at least 2. pytest-xdist starts one worker per CPU it may use.
- Podman stops the container at the command's timeout, even if Wonka has died.
- `sandbox/output.py` keeps only the first 64 KiB and last 256 KiB of each output stream,
  with a line saying how much it left out, so a flood of output takes bounded memory.
- The clones and caches have no disk or inode budget yet.

### 16.8 Shared caches

An install also mounts caches that the issues running a repository's code share, so a
hostile install can reach later installs of that repository. Later commands fetch
nothing through them.

- **Whose caches.** They belong to the repository whose code the issue runs, which
  `resolve` stamps on each toolchain as its `slug`, and sit in that repository's folder
  of the workspace, also for an issue whose changes go to another repository.
- **Read-only after the install.** Every later command mounts each shared cache
  read-only, so no issue's code changes what another issue's commands read.
- **What a later command writes.** Only the clone, where Rust builds into `target`, and
  Go's build cache, `.go-build` in the issue's own folder, which no other issue reads.
  It is kept across one issue's commands, so only an issue's first Go build compiles
  everything it needs, the standard library included.
- **Python.** The install may download the Python the repository asks for into the uv
  cache, as the image has none, and a module always runs with the folder's
  `.venv/bin/python`.
- **Python, later commands.** They get the whole uv cache read-only, with
  `UV_PYTHON_DOWNLOADS=never`, so no test can change an interpreter the next install
  reuses.
- **Go.** The install fills the shared module cache. A test reads it read-only with
  `GOFLAGS=-mod=mod`, `GOPROXY=off`, and `GOTOOLCHAIN=local`, so it fetches neither a
  module nor a toolchain.
- **Rust.** The install mounts a shared `CARGO_HOME`, which holds the registry and git
  caches. Later commands get it with `CARGO_NET_OFFLINE=true` and read-only, since a
  `config.toml` the clone's code wrote there could have the next install run a program
  with a network.

### 16.9 Rust toolchains and builds

- Every command gets `RUSTUP_TOOLCHAIN` set to the `RUST_VERSION` the image's
  configuration names, since the official images install that one toolchain and are
  read-only. An image without it leaves rustup to choose.
- `podman image inspect` reads it, and a missing image is pulled first.
- The image's `/usr/local/cargo/bin` stays on `PATH`, and `CARGO_BUILD_JOBS` is the
  container's CPU limit.
- Build scripts and procedural macros run at build time, so a `cargo test` runs the
  dependencies' code as well as the clone's, in the same container.

### 16.10 npm installs

- `npm ci` runs the dependencies' lifecycle scripts with the install's network, as a uv
  install can run a package's build. `--ignore-scripts` would break native modules.
- Wonka commits with `git add --all`, and npm writes no `.gitignore` into `node_modules`.
  So a Node folder whose `node_modules` the clone does not ignore stops before any model
  call.

### 16.11 Changes to workflow files and submodules

The container can write every file of the clone, so Wonka checks it for a change under
the protected paths, those the editing tools refuse.

- **When.** After each install, full test run, baseline run, and agent command; before it
  stages anything; and before it commits, squashes, or pushes.
- **What.** The working tree against the last commit and, before a commit or push, Wonka's
  own commits since the branch left the base branch.
- **What is left out.** During a merge or rebase, a workflow that matches either side is
  git's, not the code's. A person's commit on the branch is theirs.

**Submodules and nested repositories.** The same check, `Repository.check_protected`, also
stops on what `git/submodules.py` finds:

- A submodule pointer that differs from the last commit, or that Wonka's own commits
  changed, with the same exceptions as for a workflow. A pointer both sides of an update
  moved stops too.
- Anything in a submodule's folder but its commit's files. Git does not report files where a
  submodule is not checked out, so the folder itself is listed.
- An untracked git repository that git does not ignore, since git would stage only a pointer
  to it.
- **Git never runs inside a repository the clone's code could have made**, as its
  configuration can start programs on the host, such as `core.fsmonitor`. `git status` and
  `git diff` get `--ignore-submodules=dirty`, and `git fetch` `--no-recurse-submodules`. A
  submodule is only looked into when its repository is under the clone's own `.git`.
- **Discarding work** removes untracked repositories and empties a submodule's folder that
  changed. It keeps ignored files and an untouched checkout.

### 16.12 What a protected change does

- The run fails with an error naming each path, before anything is staged, committed, or
  pushed.
- Wonka does not undo the change: the code that wrote it would run again, and the rest of
  what it wrote is just as suspect.
- A resumed run checks the clone first, so it stops too until a person undoes the change.
- A toolchain test, lint, or type check command an agent runs is the exception, since Wonka
  already puts back every file it changes that the work had not, and deletes a repository
  it made. What it writes in a submodule's folder still stops the run.
- None of this relies on a model's review or on GitHub refusing the push.

### 16.13 Wonka in a container

- The optional image runs no repository code. Its Podman client starts each sandbox on the
  host through the socket `CONTAINER_HOST` names, with the same container, network, and
  limits as from a host install.
- That socket gives Wonka's container control of every container of the host user.
- `doctor` treats Wonka as in a container when `/run/.containerenv` or `/.dockerenv` exists,
  and fails the sandbox check there without `CONTAINER_HOST`.

## 17. Errors and logging

### 17.1 Errors

- Errors go to stderr. So do warnings on a terminal, or in a command whose output is not a
  log. Progress and the result go to stdout, the result last.
- Known failures become plain CLI errors that say what to do; unexpected ones propagate
  without custom recovery.
- In `apply`, running out of steps or time ends the round, not the command.

### 17.2 Logging

- Each command logs only Wonka's own messages, so libraries stay quiet. `--debug` adds every
  `git` and `gh` command and tool call, without file contents.
- The output of `work`, `serve`, and `clean` off a terminal is a log, as a timer, cron, or a
  service manager runs them. The output of every other command, such as `--json`, is never
  stamped.
- `output.py` wraps stdout and stderr there, so everything printed gets one header: time,
  level, and the issue or repository it is about, also on other threads.
- Text printed on stdout is `INFO` and on stderr `ERROR`. A problem Wonka carries on from is
  printed with `print_warning`.
- `output.py` also cuts long messages as it writes them, so code that prints never shortens
  its own, and `work/unchanged.py` compares them whole.

## 18. Testing

The tests need no network, GitHub token, API key, or paid request:

- Models and agents are faked, and the agent runner is also exercised with a
  real agent driven by a scripted model.
- Git operations run against temporary local remotes.
- `gh` is replaced by canned responses, and any test that would run the real
  one fails, since it would use the developer's login.
- Podman is replaced by fake subprocess results, so no test starts a container.
- The tests use a config file in a temporary folder, and run from a folder
  without `.env`.

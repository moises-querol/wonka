# Wonka: Architecture

This document explains what each part of Wonka does and how the parts work
together, and why they work that way. It is written for contributors. It leaves
out what the code already says, such as the names of functions and fields. What
Wonka does for its users, and how to install, configure, and run it, is in the
[README](https://github.com/moises-querol/wonka#readme) and the [user
guide](GUIDE.md).

**Contents**

- [Overview](#overview)
- [Code layout](#code-layout)
- [Configuration and models](#configuration-and-models)
- [GitHub and git](#github-and-git)
- [Workspace and state](#workspace-and-state)
- [Planning](#planning)
- [Carrying out a plan](#carrying-out-a-plan)
- [Lessons](#lessons)
- [Working on many issues](#working-on-many-issues)
- [Webhooks](#webhooks)
- [Supporting commands](#supporting-commands)
- [Agents and tools](#agents-and-tools)
- [Security boundaries](#security-boundaries)
- [Errors and logging](#errors-and-logging)
- [Testing](#testing)

## Overview

Wonka turns a GitHub issue into a reviewed pull request. Two commands do the
work on one issue, `plan` and `apply`, and two more drive them for many: `work`
takes the next action on every labelled issue once, and `serve` on the issues a
webhook delivery concerns. `status`, `clean`, `setup`, and `doctor`
inspect, tidy, configure, and check an installation, and `estimate`
forecasts the work left from the history of the work done.

```text
          GitHub (issues, pull requests, checks, comments)
               ▲                              │
     git, gh   │                              │ webhooks
               │                              ▼
  ┌────────────┴───────────┐        ┌───────────────────┐
  │ git layer              │        │ serve             │
  │ repository, GitHub     │        │ queue, workers    │
  └────────────▲───────────┘        └─────────┬─────────┘
               │                              │
  ┌────────────┴──────────────────────────────▼─────────┐
  │ plan · apply · work      (one issue per worker)     │
  │   agents ── tools ── the issue's clone              │
  └────────────┬────────────────────────────────────────┘
               ▼
     ~/.wonka/workspace: clones, and wonka.db (store/)
```

### Principles

- **Agents edit files; Wonka does everything else.** Planning, implementing,
  reviewing, refactoring, and resolving conflicts are tool-calling agents that
  work on a clone. Every git and GitHub operation is Wonka's own code, in one
  package.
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

## Code layout

```text
src/wonka/          # the package
  cli.py            # the command-line interface, which imports a command's module as it runs
  completion.py     # bash, zsh, and fish completion scripts, built from the CLI's parser
  settings.py       # settings shared by the commands, read from the config file
  config.py         # the settings the config file gives: roles, profiles, sections
  config_file.py    # reading the config file and its profiles folder
  repository_config.py    # a target repository's `.wonka.yaml`: its keys and their validation
  repository_schema.py    # the JSON Schema of `.wonka.yaml`, written from those keys
  repository_settings.py  # reading `.wonka.yaml` for a step, applying it, and logging it
  providers.py      # model providers and the settings of one model, with no model SDK
  models.py         # the chat models built from those settings
  model_errors.py   # the CLI message for a failed model call or agent run
  reasoning_details.py  # the streamed reasoning OpenRouter wants back
  agent.py          # the agent runner, its step and time limits, and single calls
  tool_results.py   # clearing old tool results from an agent's requests
  tools.py          # repository-scoped tools for the agents
  workspace/        # per-issue workspaces:
    issue.py        #   the workspace folders, and the log a command updates
    log.py          #   the schema of an issue's log, and the outcomes of a run
    audit.py        #   the history of runs rendered for an agent
    budget.py       #   the daily token budget of a repository
    usage.py        #   what an issue's model calls used per hour, from its log
  store/            # the only code that reads or writes Wonka's state:
    __init__.py     #   `open_store`, the one place that names an implementation
    store.py        #   the `Store` interface: its operations, no SQL or transactions
    sqlite.py       #   its SQLite implementation of the operations
    runs.py         #   a log's runs split out into `runs` rows and joined back
    history_rows.py #   the SQL of `history`: rows written, and an estimate's reads
    lesson_rows.py  #   the SQL of `lessons` and the lessons it reads back
    summaries.py    #   the SQL of issue summaries: keyset pages and grouped counts
    message_rows.py #   the SQL of `messages`: the last ones printed per subject
    outage_rows.py  #   the SQL of `outages`
    pass_rows.py    #   the SQL of `last_pass`: when the last `work` pass finished
    usage_rows.py   #   the SQL of `usage`: rows saved per hour, and their totals
    waiting_rows.py #   the SQL of the inbox: the waiting issues' columns
    pull_requests.py #  the SQL of `pull_requests`: each pull request's state
    tables.py       #   the schema at the head, declared for Alembic to compare against
    schema.py       #   the schema's revision check, its upgrades and downgrades, and backups
    branch.py       #   the database a branch's checkout uses: the live one or its copy
    batch.py        #   Alembic's SQLite batch copies, made to skip generated columns
    migrations/     #   Alembic's environment, and the schema's revisions in versions/
    flock.py        #   `flock`s: holding an issue, and the gate an upgrade waits on
  environment.py    # running a clone's own code: install, tests, linter, tools
  install_record.py # what a clone's last installs read, so an unchanged one is skipped
  lockfiles/        # the packages an install fetches:
    rule.py         #   refusing the ones not on the base branch nor approved for the issue
    model.py        #   a package, and strict reading of a file
    python.py node.py go.py rust.py  # what each toolchain's files fetch, with no I/O of their own
  dependencies/     # the packages new to a repository, until they are approved:
    resolution.py   #   what is asked of a language's resolver, and what it answers
    resolver.py     #   the resolver of each language, and the check of its answer
    python.py       #   the one for Python: uv, which builds only what a person accepted
    node.py         #   the one for Node: npm, which runs no script
    npm.py          #   a release's facts, the only code that knows the npm registry's API
    golang.py       #   the one for Go: go get, which only downloads
    goproxy.py      #   a release's facts, the only code that knows Go's public services
    cargo.py        #   the one for Rust: cargo add, which compiles nothing
    crates.py       #   a crate's versions and facts, the only code that knows crates.io
    semver.py       #   the order of versions, and cargo's version ranges
    working_copy.py #   the folder they work in, emptied before each use
    uv_files.py     #   edits to its files that keep uv from building, and their undoing
    pypi.py         #   a release's files, the only code that knows PyPI's API
    checks.py       #   what each package fails: pure checks over facts others fetch
    osv.py          #   its known reports, the only code that knows OSV's API
    web.py          #   the limited requests that the modules of OSV and the registries send
    cvss.py         #   the base score of a CVSS v3 vector
    record.py       #   the list as the issue's log keeps it
    listing.py      #   the list as the issue and the pull request show it
    allow.py        #   what approves the list: `/wonka allow`, or every check passing
  targets.py        # which repository an issue changes, and its branch names
  profiles.py       # the planned and merged profiles in an issue's log
  guidelines.py     # the repository's own guidelines, for an agent's request
  confined.py       # reading and mounting clone and cache paths through no link
  skills.py         # the repository's Agent Skills: their index and the commands they permit
  lessons.py        # lessons Wonka learned on a repository
  redact.py         # short, secret-free logs of a command's output
  retry.py          # how long to wait before retrying a third party
  bot.py            # the name Wonka gives to what it does automatically
  output.py         # the time, level, and issue in front of each message of a command that logs
  spinner.py        # a spinner that shows a model request is still running
  plan/             # the `plan` command, and reading a plan:
    document.py     #   a plan's Markdown split at its `##` headings, and its JSON
    sections.py     #   the sections Wonka reads: refusal, split, criteria, steps
  table.py          # token counts made short and columns lined up, for a command's table
  apply/ serve/ status/ usage/ clean/ doctor/ setup/  # one package per command
  estimate/         # the `estimate` command:
    command.py      #   its two phases, from the CLI's arguments
    history.py      #   a finished issue's history rows, from its log and GitHub
    sizing.py       #   each open issue's size, toolchain, and blockers
    figures.py      #   the figures of a size, model, and toolchain, and the built-in table
    forecast.py     #   each issue's figures and its schedule
    schedule.py     #   scheduling over "blocked by" links, and the longest chain
    output.py       #   the estimate as a table
  work/             # the `work` command:
    command.py      #   picking each labelled issue and taking its next step
    in_review.py    #   the open pull requests, and the places left under the limit
    endings.py      #   the pull requests that ended since a pass saw them open
    unchanged.py    #   leaves out messages an earlier pass already printed
    commands.py     #   the `/wonka` commands in an issue's comments
    credit.py       #   the pause while a model account is out of credit
    status.py       #   the status comment on an issue
    sub_issues.py   #   a split's pieces, filed as sub-issues and followed
  git/              # git and gh: clones, GitHub API, identity:
    process.py      #   the subprocess runner shared by the git and gh wrappers
    repository.py   #   local git operations on one clone
    committed.py    #   one file of a commit, through no link
    conflicts.py    #   the conflicts an update left in a file
    host.py         #   the one GitHub web and API host Wonka uses
    account.py      #   who Wonka acts as: the user of `gh`, or a GitHub App
    records.py      #   repository and issue references, and the records read from GitHub
    payloads.py     #   those records read from the JSON GitHub's API answers with
    github.py       #   issues, sub-issues, comments, and pull requests through `gh api`
    merging.py      #   merging pull requests, directly or through a merge queue
  sandbox/          # Podman: the containers that run a clone's code, and the `sandbox` command
  toolchain.py      # the image and commands that install, test, and lint a clone
  defaults.toml     # the shipped config: each toolchain's image and default version
  prompts/          # packaged prompts and the fencing of untrusted text
skills/             # agent skills in the Agent Skills format, and the POSIX script that installs them
tests/              # the tests, in the same folders as the package they cover
docs/               # the guide, the architecture, the FAQ, and the published `.wonka.yaml` schema
.github/workflows/  # CI, the release to PyPI and GHCR, the documentation site, and merging Dependabot's minor and patch updates
deploy/             # systemd user units that run `serve` and, from timers, `work` and `clean`
dockerfiles/        # the optional image of Wonka itself, built from the release wheel
SECURITY.md         # how to report a vulnerability
```

## Configuration and models

The config file is never read from a clone: a clone's code is untrusted, and
the file decides which branches Wonka force-pushes. It is checked completely
when it is loaded, so a mistake stops a command before anything is cloned, and
the rest of Wonka can trust its values. A test keeps the example config equal
to the code's defaults.

**Shipped defaults.** No image or registry is named in Wonka's code, and a
test fails on a module that names one. The package ships `defaults.toml`,
whose `[toolchains.<name>]` tables name each toolchain's image and default
version, and the config file is read over it: each key a user's table sets
replaces the shipped one. Updating an image is then a config change, never a
release, and a new toolchain needs a table there. An image's `{version}` is
filled where a folder's toolchain is resolved, from the version its files
declare, so the config keeps the template.

Before any work, a command loads the environment, the config file, and the
profiles folder beside it, and checks that the keys of the models it will use are set.
`doctor` reports the same problems as checklist lines instead.

**The repository's file.** A target repository's `.wonka.yaml` changes the
settings of the steps on it, read through the same module-level getters as the
config file:

- A step reads it once its clone is fetched, validates it against the config
  as loaded then, and sets the result in a context variable for the rest of
  the step; the getters lay it over the config file's values and apply the
  operator's limits last, on each call.
- `plan` and `apply` each open a scope that starts with no file and restores
  the one before it, so `serve` and `work` steps on several repositories at
  once, each in its own thread and context, read their own settings.
- The base branch is set on the clone after the file is read, since the file
  may name it; the file itself always comes from the default branch, so this
  cannot loop.
- An issue's `Base:` line is set on the clone after that, so it outranks the
  file. `plan` reads it until the issue has a plan and records it in the
  issue's log as `base`; `apply` sets the recorded one, so every reader of the
  clone's base branch sees it. `src/wonka/issue_base.py` parses the line and
  comments once when it is edited later (`base_reported` holds what was
  reported).
- One table of keys defines each setting's type and values; the validator and
  the JSON Schema published with the documentation site are both written from
  it, and a test fails when the committed schema differs.

**Models.** Each agent or model call has a role, and each role runs one
profile: a model and its tuning. Every tuning setting comes from that one
profile, so no setting outlives a move to another one. A model is named exactly
in the config, so a typo is an error; only the one-off environment
variable may guess a provider from a model's name.

**Providers.** A provider is an address, a key, and one of four APIs (OpenAI
chat completions, OpenAI Responses, Anthropic Messages, or Gemini's own), so
adding one takes a config table and no code. Providers differ in ways Wonka smooths over:

- **Reasoning effort.** Every provider takes the same levels, and each is sent
  its own nearest name for the level asked for.
- **Reasoning across turns.** DeepSeek refuses a later request that does not
  send back the model's reasoning, and Qwen Cloud and Z.ai's GLM answer worse
  without it. Only the Anthropic client sends it back, so all three are spoken
  to through their Anthropic-compatible APIs. Gemini instead attaches its reasoning to tool
  calls. Its own client sends it back; over its OpenAI-compatible API the
  OpenAI chat client drops that field, so Wonka keeps it and sends it back.
  OpenRouter streams the reasoning as `reasoning_details` fragments, which
  that client drops too, so Wonka joins them back into whole entries and sends
  them with the assistant message.
- **Token counts.** Gemini's OpenAI-compatible API repeats an answer's usage
  in several streamed chunks, which the OpenAI client adds up, so the built-in
  `gemini` provider uses Gemini's own API, whose client counts each answer
  once.
- **Output caps.** Some providers get a cap on one answer: the Anthropic client
  would otherwise cut an unknown model very short, and a model that loops on
  MiMo would otherwise run on for a very long time.

**Streaming.** Every model streams its answers, so a timeout waits for the next
piece of an answer rather than for an answer that reasons for minutes. A model
that keeps streaming never trips that timeout, so the agent's time limit stops
it instead.

**Retries.** The clients' own retries are off, so every retry is Wonka's and is
logged. A request that fails before the answer began is retried, whether refused
as busy, unable to connect, or timed out: a spent quota will not recover, and a
retry after the answer began would repeat what was already streamed.

**Model SDKs.** Importing the model SDKs takes seconds, so a command that
calls no model never imports them:

- Only `models.py`, `agent.py`, `model_errors.py`, and the modules that import
  them may import a model SDK: `anthropic`, `openai`, `google.genai`, and the
  LangChain packages.
- `config.py`, `settings.py`, and the store read model settings from
  `providers.py`, which imports no SDK.
- The CLI imports a command's module only when that command runs, so `status`,
  `usage`, `log`, `lessons`, `db`, `clean`, and `--help` load no SDK, nor does the
  Tab completion refresh every command runs.
- `clean` imports the learning step only when a merged issue is left to learn
  from.
- A command that calls a model wraps its `run` in `model_errors.explained`,
  which turns a provider's error into `ModelCallError` with the message the
  CLI prints; the CLI catches only that.
- A test runs each of those commands in a fresh Python and fails on any SDK
  module it loads.

## GitHub and git

One package is the only place that runs `git` or `gh`. Commands call it; agents
have no access to it.

**Retries.** Every request to GitHub or a remote is tried up to four times with
growing, randomized waits, longer after a rate limit. Reads, pushes, and requests
that repeat harmlessly are retried after any passing failure. A `POST` or `PUT`,
which could comment or merge twice, is retried only when GitHub certainly did not
carry it out: a rate limit, or a connection that never opened. Other failures,
such as a 404 or a refused login, are raised at once.

**The clone.** Each issue has its own clone. Clones are blobless, so they are
fast but keep full history. The base branch is set when a clone is opened, so
everything measured against it uses the same branch without callers naming it.

**Updating a branch.** A branch catches up with its base by rebase or merge. An
update that conflicts is aborted, leaving the branch as it was, and the run
then [resolves it](#resolving-conflicts). Whether a branch conflicts is found
without changing it, by merging in memory with `git merge-tree --write-tree`,
which needs git 2.38 or later. A rebase can stop on a commit when that merge
does not conflict: the update that starts the run finds it, and the run
resolves it. A false alarm costs a `conflicts` run whose update applies
without the rebase agent.

**The GitHub API.** Almost everything goes through `gh api`. Draft changes and
review threads use GraphQL, since REST can neither change a draft nor show
threads. A commit's checks are its check runs together with the latest commit
status of each context, which has no Actions log. A failed Actions job's log is
cut to the part before its last error, since the steps after a failure say
nothing about it.

**Hosts.** One command, installation, and workspace work with one GitHub host,
github.com or an Enterprise one. Issue and repository references accept only
URLs on that host, and `.` and `..` are refused as names, since names become
folders.

**Forks** are out of scope by decision: Wonka is for repositories its user can
push to.

**Whose comments count.** A comment is read when its author's repository role
or login is trusted. No wider role than those the user guide lists can be
trusted, since anyone has one on a public repository. Untrusted comments,
comments carrying Wonka's reply marker whoever posted them, and `/wonka`
commands never reach a model; only the guidance of a `/wonka plan` does, fenced
as a comment.

A person's comment that links a CodeRabbit Verify scenario is read with that
scenario's fix prompt, cut from CodeRabbit's own Verify comment on the pull
request and fenced under CodeRabbit's name, never inside the person's words.
Plan amendments and lessons leave it out, as they do any bot's comment.

### Identity

Wonka acts through an account, chosen per command, that supplies credentials,
the identity of commits, and the name that signs posts. It is either the user's
own login or a GitHub App.

The identity reaches each git command through that command's environment, and
Wonka's git commands never read the host's global or system git configuration.
So a URL rewrite there cannot send a push over the user's SSH key, and nothing
there signs or names a commit as the user. Commits a rebase replays keep their
author and are committed under Wonka's identity.

Credentials also travel only through the environment of the command that needs
them, so no token is stored in a clone or passed as an argument, and a missing
credential fails fast instead of prompting. Every git command in a clone gets
the `gh` credential helper and the account's token, not only fetches and
pushes: a clone is partial and downloads file contents on demand, so a local
rebase, merge, or diff may need to authenticate too.

**GitHub App tokens.** An App signs a short-lived request with its private key
and exchanges it for an installation token limited to one repository. The token
is kept per repository and renewed before it expires, so a call longer than an
hour keeps working. It never appears in Wonka's own environment, arguments,
log, or errors. An App that is misconfigured, or not installed on the
repository, stops the command before anything is cloned.

## Workspace and state

Each issue has its own folder of clones under its own repository, whose
layout is in the user guide. Everything else Wonka keeps lives behind the
`Store` interface in `store/`, the only code allowed to read or write it.
Commands ask it for a log, plan, lessons, baseline, budget, hold, or outage
by name; it exposes no SQL, transaction, or connection. Issues that
change one repository share only that repository's lessons, test baseline, and
daily token budget. `status`, `clean`, and `work` find issues in the store,
never by walking folders.

**Getting the store.** Commands call `settings.workspace_store()`, the store
of the configured workspace and GitHub host; code given a workspace path calls
`store.open_store(path, host)`. `open_store` is the only code that names an
implementation and returns one store per workspace and host, so moving the
state to another database changes `store/` alone. Callers name repositories by
slug; the store adds its host. `store.substitute(path, store)` puts
another store in its place while a block runs, for a test double.

**The store.** Its implementation keeps one SQLite database, `wonka.db`, at
the root of the workspace, through the standard library's `sqlite3`:

- WAL mode, so readers never wait for a writer.
- Tables: `repositories` (host, owner, name), `issues` (log, plan,
  timestamps, parent), `runs`, `lessons`, `baselines`, `usage`, `outages`,
  `messages`, `last_pass`, `history`, and Alembic's `alembic_version`.
- `issues.log` holds the log without its runs; each run is a row of `runs`.
  - Columns: `issue_id`, `run` (unique with `issue_id`), `trigger`,
    `started_at`, `finished_at`, `outcome`, and `body`, the rest of the run
    as JSON.
  - A column key whose value is null stays in `body`, so a run reads back
    with exactly the keys it was saved with.
  - `Store.log` joins the runs back in run order, always with a `runs` list;
    callers see one log.
  - `save_log` writes only the runs that changed or are new, and deletes the
    runs the saved log no longer lists. A log whose `runs` is not a list, or
    whose run lacks an integer `run` or repeats one, is refused.
  - Deleting an issue deletes its runs; `forget` also deletes the runs of
    the rows it keeps as markers.
  - Revision `0004` moves every run of every stored log into `runs`, after
    checking every log first; a log that cannot move fails the upgrade with
    its issue and run named. Its downgrade puts the runs back at the end of
    each log.
- `history` holds one row per finished issue and model, keyed by repository,
  issue number, and model label, with no link to `issues`, so `forget` leaves
  it. Its rows are written once, as the pull request's ending is recorded,
  from the log and GitHub.
  - An estimate reads a key's newest merged rows, at most a limit, by
    `ended_at`: `Store.project_history` for one repository and
    `Store.owner_history` for every repository of an owner.
  - `history_by_repository` (repository, `model`, `planned_size`,
    `ended_at`) serves a repository's read, and `history_by_model` (`model`,
    `planned_size`, `ended_at`) an owner's. Each read walks its index range
    already in `ended_at` order and stops at the limit, with no sort.
  - Both name their index with `INDEXED BY`: an owner's repositories on the
    leading column would lose the order and sort, and the owner's index
    would read every row of a key for a small repository.
  - A toolchain matches with `instr` on the comma-joined `toolchains`, not
    `LIKE`, whose `_` and `%` match any character.
- An issue's `title`, `status`, `branch`, `pull_request`, and `waiting` (the
  situation of `waiting` in its log) are generated columns read from its log,
  for queries; the log stays the one source.
  - Since revision `0006`, all but `branch` are stored: computed as the log is
    saved, not as they are read, so summaries filter and count them without
    parsing a log. `branch` is computed as it is read.
  - Revision `0010` adds `waiting_phase`, `waiting_next_step`,
    `waiting_since`, `issue_url`, `pull_request_url`, and `log_version`
    (the log's `version`), computed as they are read, for the inbox.
  - Each column names a path in the log, so a log version that moves one
    of those paths needs a revision that changes its column too.
  - Revision `0005` adds `waiting` by copying `issues`: a column SQLite adds
    in place lands on the last column's line of the table's SQL, which
    SQLAlchemy then reads as part of that column's expression.
- `issues.plan` holds the plan as JSON:
  `{"version": 1, "preamble": "...", "sections": [{"title": "...", "body": "..."}]}`.
  - A section starts at a whole line beginning `## ` outside a code fence;
    `###` headings and fences stay in its body.
  - `plan/document.py` is the one place that splits a plan so;
    `plan/sections.py` reads a plan's sections through it too.
  - It encodes and decodes the JSON; the store takes and
    returns Markdown, which reads back byte for byte.
  - Revision `0002` converts existing plans, and its downgrade converts
    them back to Markdown.
- An issue records `created_at` at its first log or plan, and `finished_at`
  at the first save of a merged or closed status, until a later status is
  neither.
- Its `updated_at` is the log's `updated_at` when a log is saved, and the
  time of a plan's save.
- A sub-issue Wonka filed for a split names its parent; deleting a parent
  deletes its sub-issues.
- `forget` clears an issue's log and plan and those of its sub-issues, and
  deletes each row no lesson names and no other row has as parent, deepest
  first; the others stay as empty markers.
- `forget_lessons` deletes a repository's lessons, `forget_archived_lessons`
  every repository's lessons archived before a time, both then deleting the
  empty marker rows only those lessons kept, and their parents that become
  empty. `lesson_repositories` lists the repositories with a lesson.
- `finished_at` reads an issue's `finished_at`, which `clone_days` counts from.
- `forget_backups` deletes the copies an upgrade or downgrade made, older than
  a time or all, by their files' modification time.
- A lesson keeps its rule alone, its status (`active`, `archived`, or
  `disabled`), and its origin: `learned`, with the issue it was learned on
  and the URL that taught it when one did, `compiled`, or `person`. Only
  active lessons reach agents and compilation. `lessons.py` adds the source
  back when it shows a lesson, as `(#N)`, `(owner/repository#N)`, or
  `(compiled)`.
- An outage is one row per model, with a reason and a detail whose
  credentials are redacted.
- `CHECK` constraints keep known values in the enumerated columns, a source
  issue on learned lessons alone, and usage from going negative.
- The unique (`issue_id`, `run`) index of `runs` serves reading an issue's
  runs in order.
- Indexes beyond the keys and unique constraints: `issues_by_parent`
  (partial, on non-null values), `lessons_of_repository`
  (repository, kind, status, position), and `lessons_by_source` (partial),
  which `forget` and the foreign key check of deleting an issue use.
- The summary indexes are partial on `log IS NOT NULL OR plan IS NOT NULL`,
  which each summary query repeats, so markers stay out.
  - A log spills its row over several pages, so a summary that read the
    table would read every log's pages; the indexes keep counts and pages to
    their shown rows.
- `issues_summarized` covers every column a page filters or sorts by:
  `updated_at` first, then repository, `status`, `finished_at`, `waiting`,
  `pull_request`, `number`, `created_at`, and `title`.
- `issues_by_repository` (repository, `updated_at`) holds each repository's
  issue count and last save.
- `issues_unfinished` holds the unfinished issues, by repository, with every
  column a count of them filters by.
- `issues_by_finished` (`finished_at`, repository, `status`) holds the
  finished issues, so a count of those finished since a moment reads only
  them.
- No index covers a generated column computed as it is read: it would parse
  the whole log on every save. The unique (host, owner, name) index serves
  lookups by host and owner.
- `pull_requests` keeps, per issue, the pull request `number` its state is
  of, its `checks`, `review`, and `mergeable` with the time each changed, and
  `learned_at`, the last change. It is keyed by `issues.id` with `ON DELETE
  CASCADE`, and `forget` clears it.
  - A row of another number than the log's pull request reads as none, so
    a new pull request starts from nothing.
  - `Store.learn_pull_request` reads and writes a row in one transaction,
    and only for an issue whose log records that pull request.
  - `pull_requests_by_learned` indexes `learned_at`.
- `Store.summaries` answers a page of issues from the columns of `issues`,
  `runs`, and `pull_requests` alone: no log is read.
  - A `SummaryFilter` matches statuses, finished, waiting, pull request, its
    checks, review, and mergeability, a title part, and times of the last
    save or first finish; `updated_since` also matches a pull request state
    learned since.
  - Orders: updated, created, number, title, status, or repository, either
    way, ties broken by row id.
  - Pages are keyset: the cursor holds the last row's sort key, so a page
    costs the same however deep, and one of another order is refused.
  - Each row carries its run count and latest run from `runs` columns.
  - A page scans `issues_summarized` by name (`INDEXED BY`) and `CROSS JOIN`s
    `repositories` after `issues`: with a store's statistics, SQLite would
    sort a whole other index or read the table instead.
  - A page of `finished=False` scans `issues_unfinished` instead, and sorts
    the few issues it holds rather than walk every issue.
- `Store.waiting_issues` reads every unfinished issue that waits, with each
  field the inbox shows, in one query by `issues_unfinished`; SQLite parses
  only those rows' logs, for their columns computed as they are read.
- `Store.count_summaries` counts, per repository, the issues each named
  filter matches, with one `SUM(CASE ...)` per filter.
  - Each filter is counted over only the issues it can match: the
    unfinished ones, those finished since its earliest moment, or all.
  - A filter on `finished=False`, on statuses none of them merged or closed,
    or excluding both, matches only unfinished issues: `save_log` sets
    `finished_at` exactly when it saves merged or closed.
  - One query per part, each by its index by name, grouped by repository
    before joining `repositories`.
- `wonka clean` ends with `Store.optimize`, which runs `PRAGMA optimize`, so
  the planner's statistics follow the tables as they grow; a failure is
  logged only.
- Each thread keeps one connection, opened again after a fork or a failed
  transaction, so threads and forked processes share the store safely and a
  command reading every issue opens one connection, not one per read.
- An operation that reads before it writes, such as adding or compiling
  lessons, adding to the daily budget, or saving a log, is one `BEGIN
  IMMEDIATE` transaction, so concurrent `serve` workers and `work` passes never
  lose each other's writes. Callers never open one.
- The schema stays portable to Postgres, the intended second implementation:
  a log and a plan are JSON text, times are ISO 8601 UTC text, ids are plain
  integer keys, conflicts use `ON CONFLICT`, and nothing relies on SQLite's
  type affinity.
- The store's tests take the implementation from one fixture, so a later one
  runs them unchanged.

**Migrations.** The schema changes only through Alembic revisions in
`src/wonka/store/migrations/versions/`, shipped in the package. The store
uses SQLAlchemy only for Alembic, its engine and the declared schema; its
queries stay `sqlite3`.

- `store/tables.py` declares the schema at the head as SQLAlchemy Core
  tables, no ORM: generated columns as `Computed(..., persisted=False)`,
  CHECKs as named `CheckConstraint`s, partial indexes with `sqlite_where`.
- Its naming convention names every constraint, so autogenerate renders the
  same names and a revision can drop one by name.
- Autogenerate writes a revision from the difference between `tables.py`
  and a database at the head; `alembic check` fails on any difference.
- Autogenerate does not compare CHECKs, generated columns' expressions, or
  partial indexes' `WHERE`; a test compares the head's `sqlite_master` with
  what `tables.py` creates, which covers them.
- Revisions alter tables in batch mode, as SQLite alters little in place.
  `batch.py` makes a batch copy leave generated columns to SQLite, which
  refuses inserts into them.
- Migrations run with foreign keys off, since a batch copy drops a table
  others point at; `PRAGMA foreign_key_check` runs before the transaction
  commits and fails it on any broken key.
- Revision `0001` creates the schema from nothing. A database records the
  revision it reached in the one row of `alembic_version`.
- The store configures Alembic in code, from the installed package's path;
  `alembic.ini` at the root is for developers only.
- Never edit a revision a release shipped: a database records only the
  revision it reached, so an edited one never runs where it is needed.
- A revision that moves data keeps a frozen copy of the code it runs rather
  than importing it, so a later change to that code leaves it as shipped.
- Prefer additive revisions: add the new shape and move the data in one
  release, and drop the old shape in a later one.
- Every revision ships a `downgrade()` that restores the schema before it,
  keeping the data that schema can hold. A test over every shipped revision
  upgrades a populated database one step, downgrades it, and compares the
  schema and rows with those before.
- The revisions form one line, with one head; CI fails on more than one.
- `wonka db downgrade` takes a database back to an older revision or to
  `base`, with the upgrade's safeguards: it refuses while its own process
  holds an issue, takes both lock files, reads the revision again, and
  refuses a target not below it.
- A downgrade copies the database to `wonka.db.v<revision>.backup` and checks
  the copy first, then runs every step, newest first, in one transaction; a
  failing step is named and leaves the database as it was.
- A store upgrades a database older than its head again when it opens it, so
  a downgrade sticks once the older Wonka is installed.
- A store upgrades the schema once per process, when it first opens the
  database, before it holds any issue; a process that holds one refuses to
  upgrade rather than wait on itself.
- `open_store` and `wonka db` open the database `branch.database` chooses,
  so a Wonka run from an unmerged branch never upgrades the live one past
  what the Wonka from `main` reads:
  - The CLI parses `WONKA_DEV` once, before the command runs, and turns
    branch copies on or off for the process; the store never reads the
    environment.
  - Without dev mode, a branch whose head an existing live database is behind
    raises `SchemaChangedError` before anything opens it; otherwise the
    live database is used.
  - The checkout is the folder two levels above the `wonka` package, when it
    holds `.git`; an installed package has none.
  - The branch is read from `HEAD` in its git folder, a worktree's included,
    with no `git` process; a detached HEAD is `detached-<commit>`.
  - On a branch other than `main`, an existing
    `wonka.db.branch-<branch>` is used; otherwise, a live database behind the
    branch's head is copied there, online, checked with `PRAGMA quick_check`
    under a name of the process's own, and hard-linked into place, so two
    processes never both create it.
  - A live database at the head, or newer, is used as before.
  - A copy keeps its schema lock files in `locks/<copy name>/`, so its
    upgrade never waits for holds on the live database; issue holds stay in
    `locks/`, shared with the live database, as the clones are.
- The upgrader takes `locks/upgrade.lock` exclusively, to announce itself,
  then `locks/schema.lock` exclusively, which waits for every hold to end.
- Every hold takes `schema.lock` shared for its whole duration, after briefly
  taking `upgrade.lock` shared, so a new hold waits while an upgrade is
  announced.
- The upgrader then begins one `BEGIN IMMEDIATE` transaction and reads the
  revision again in it, as another process may have upgraded meanwhile.
- A database that held data is copied to `wonka.db.v<revision>.backup`, and
  the copy must pass `PRAGMA quick_check`; a bad copy is deleted and stops
  the upgrade.
- Every pending revision runs in that one transaction, so a failing revision
  is named with the database and leaves it as it was, tables and revision.
- SQLite's DDL is transactional there because the engine turns off
  pysqlite's own transaction handling and begins each transaction itself.
  It turns foreign keys off, as above, and pools no connection.
- Every transaction reads `alembic_version` first, on its own `sqlite3`
  connection. A revision other than the code's head, read once per process
  from the revisions, raises `SchemaChangedError`, which names the database
  and both revisions. A revision this Wonka does not know is a newer Wonka's,
  so it says to upgrade Wonka; an older one, as after a downgrade, says to
  run Wonka again or install the older Wonka.
- `SchemaChangedError` is no `ValueError`, so nothing that goes on past one
  issue's failure swallows it: a `work` pass takes no further issue, `serve`
  takes no new action and shuts down, and every command exits 1.
- The sandbox mounts only the clone and caches, so no agent can reach the
  database; agents get the plan, lessons, and audit log, which holds each
  round's report, in their requests.

**The hold.** A command that changes an issue holds it through the store, so
two commands never change one issue at once. The SQLite store takes a kernel
`flock` on the issue's file in `locks/`, which the kernel releases when the
holder dies, even by `SIGKILL`, so a hold never needs a host or pid to be
judged stale. Postgres would use a session advisory lock, which the server
releases when the connection drops. The file records the holder's pid, for
the refusal message only.

**Usage.** The store keeps what model calls used in `usage`: requests, seconds,
and tokens by kind, one row per UTC hour, issue, role, model, and effort.

- `workspace/usage.py` works the rows out from the issue's log, where each
  request has the time it ended. They are saved at every round boundary and as
  a call ends, with or without a daily limit set.
- A row holds a total, not an addition, so saving it again counts nothing
  twice.
- Rows name their issue by repository and number and outlive its log.
- No price is kept, as prices change; a cost follows from the tokens.
- The daily budget is the sum of a repository's rows of the UTC day.

**An outage.** The store keeps each model whose provider refused a `work`
call or `serve` action for lack of credit, and since when; a second refusal
of that model keeps the first. The next calls and actions check those models
before anything else, and end a model's outage once its provider answers or
no role runs on it.

**The log.** The log is the issue's status and the state `apply` resumes
from. It records the issue, each run with its rounds, tests, and verdicts, the
comments already handled, the labels and comment Wonka put on the issue, and
token usage, per agent and per model request. Each agent and model call records the profile and effort it ran
with; an agent also records its step limit and, when one stopped it, whether
that was the step or the time limit. `last_step` names where the last call got to and any error it stopped
on, apart from `status`, whose values decide what the next call does. `code_steps`
records every process Wonka runs of the clone's code, with its command, times, exit
code, and failed output; a person's `wonka sandbox` session stays out of it. Any
command output or error the log saves is cut to its last 4000 characters, after removing the credentials Wonka can recognize; that
is a net, not a boundary. The log is saved whole after every agent step and
phase change, so a crash loses at most one step. A log of another version
is refused.

**Profiles.** The log also records a profile of the plan a run applies, from
the plan's text alone, and of the pull request once merged, from GitHub's list
of its files. Both classify files by the same rules, so the planned and the
actual change compare directly.

**The audit log.** The log is also the agents' memory. Every implementation and
review agent receives the rounds of all runs, without usage or times. Past a
size limit the oldest rounds are dropped, and the latest is always kept.

## Planning

`plan` takes an issue and saves its plan in the store:

1. It reads the issue and its trusted comments, and prepares a clone. A clone
   on another branch than the base is left alone, because that branch holds
   work in progress. When the issue may change several repositories, it
   clones each into the issue folder's `candidates/<owner>/<repo>` instead.
2. A read-only planning agent explores the clone, given the prompt, the issue,
   the guidelines, the index of the repository's skills (each one's name and
   description), and the lessons. No other repository text is sent up front:
   the agent reads a skill's `SKILL.md` with its tools when it needs it.
   With several clones, its tools read each under its `<owner>/<repo>/` path,
   and it gets each repository's guidelines, skill index, and lessons.
3. The agent's final message is saved as the plan. It follows fixed sections,
   including the acceptance criteria the review later judges, limited in number
   since the review judges each one. A plan with no steps or no criteria is
   not saved, unless it is one of the kinds below that are not carried out.
   With several candidate repositories, a plan to carry out names one under
   `## Repository`, and the log records it as the repository the issue
   changes; the work then clones it into the issue's own clone folder.

Four kinds of plan are not carried out: one that refuses its issue, one that
splits it under `## Split` into pieces, one pull request each, every piece
naming its repository and criteria, what it shares with the others, and the
pieces that merge first; one with no
steps that leaves everything to a person under `## For a person`, and one with
no steps that finds the issue already done under `## Already done`. All are
kept, so a person can read them and act; `work` closes the issue of the last
kind once for each plan, and files the pieces of a split as sub-issues, as
Working on many issues describes. A split whose piece already names an issue
is not saved, so only Wonka names them.

## Carrying out a plan

`apply` is a sequence of stages, and one call stops at the first that says
there is nothing more to do. It can be called at any time: it works out what to
do from GitHub, the clone, and the log.

### Check the pull request

Before touching the clone, `apply` checks the pull request the log records. A
merged one finishes the issue, once its profile has been read, and the issue
is closed when it is still open: GitHub's closing keyword does not always
close it. The issue is looked up once per merge, so a person may reopen it. A
closed one
ends the call too, but is looked up again each time, so reopening it resumes
the work.

### Prepare the clone

A rebase or merge an interrupted call left behind is aborted, which restores
the branch, and a refactor a dead call left unfinished is discarded. Wonka then
finds or creates the issue's branch, adopting an existing one only under its
own branch prefix, so a branch someone else made is never taken over. The
remote branch is the source of truth: the clone's branch is reset to it,
dropping commits only the clone held, which the log names, and uncommitted
changes. It is never rebased or merged onto its own remote, so whatever a person
pushed, amended, or force-pushed there is what the run goes on from.
It checks whether the branch conflicts with its base and detects the
toolchains, but neither changes the branch nor installs anything yet: most
calls find nothing to do, and their clone stays at the remote branch. A call
that starts a run first updates the branch with its base, as `branch_update`
says, then detects the toolchains of the updated files.

### Choose what to do

Wonka reads the pull request's new trusted comments, and one model call sorts
them into those that ask for something and those that do not. It also reads the
checks on the pull request's latest commit. What it found, the plan, and the
clone then give the reason for a run, the first of these that applies:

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

Wonka never waits for checks. Failed checks join whatever run is next, so
comments and failures that arrive together are handled in one run.

**The bot limit.** Review bots review every push, and Wonka pushes in answer,
which could go on forever. So runs started only by bots are counted, and at the
limit bots are ignored until a person's comment or a new plan resets the count.

### Install

Once a run is to start, before the baseline, each toolchain's install command
runs without changing the lock file, since the update may have brought new
dependencies and installing must not look like work. Resolving conflicts
installs again afterwards, for the same reason. The default Python and Node installs are
skipped while their command, image, and the files they read (`uv.lock`,
`pyproject.toml`, and `.python-version`, or `package-lock.json` and
`package.json`) are unchanged since that folder's last successful install and
its `.venv` or `node_modules` is still there. `install_record.py` keeps their
fingerprints in the clone's `.git` folder, so a new clone installs again. Go
and Rust, whose modules and crates live in a cache outside the clone, and a custom install command,
which may read any file, always run.

### The lock file rule

An install is the one step with a network, and what it fetches is decided by
files an agent, a guideline command, or an update onto the base can change.
So `install_dependencies` first compares the clone with the base branch and
the packages approved for the issue, and raises `LockFileError` before any
container starts.

- **When.** Before every install of `apply`, even one that would then be
  skipped, and again before each further toolchain's, since the install before
  it ran code. `wonka sandbox --install` is a person's command and is not
  checked.
- **Compared by package.** A package is its name, version, source, and hashes,
  so a reformatted file or a new version of the project itself passes. A
  removed package or hash passes; a package that lost every hash does not.
- **Where the packages come from.** `uv.lock`; `package-lock.json` and
  `npm-shrinkwrap.json`; `go.mod` with `go.sum`, and `go.work`; `Cargo.lock`.
  Each is read in the toolchain's folder and the ones above, where a workspace
  may have its root. A custom install command is checked against all four
  toolchains' files.
- **What no lock file holds.** The build requirements of the Python projects
  uv builds, and dependencies in `package.json` that name a URL, a git
  repository, or another package, count as packages: uv and npm fetch them
  whatever the lock file says.
- **Settings.** `uv.toml` and `[tool.uv]`, `.npmrc`, and cargo's `config.toml`
  can send an install elsewhere, so their settings must match the base
  branch's, except those an install does not read.
- **Go's whole graph.** Below Go 1.17, or in a workspace, `go mod download`
  fetches modules `go.mod` does not list, and a removed line can select another
  version. There every change of the requirements counts, a removal too.
- **Approved packages** count only in the lock file they were approved for, with
  their version, source, and hashes; one approved without a hash counts only
  as that same entry, without one. A build requirement counts by its name,
  range, and source, as on the base branch, since nothing pins more of it. They
  add to the packages alone: settings must still be the base branch's.
- **The base** is the fetched remote branch, read with git and never from the
  working tree. While the branch is not updated onto it, the commit the branch
  left from counts too, as a branch with conflicts is installed before they
  are resolved and may still hold packages the base has since replaced. That
  commit is in the remote base branch's history, so no change on the branch
  can move it to an unapproved one.
- **It fails closed.** A file that is a link, cannot be parsed, or has an
  unexpected shape stops the issue, naming the file. Names are cut and cleaned
  for the error, which gives no URL, as one may hold a token.

What the clone's own code downloads during an install, such as from a
`setup.py`, an npm script of the project, or a program `.python-version`
names, is not compared.

### The checks on new packages

`wonka.dependencies` decides whether packages new to a repository need a person
to accept something about them.

- **Facts in, verdicts out.** `check_packages` does no I/O. It takes each
  package with its registry facts, its reports, why OSV gave none, the
  exemptions, and the time. It returns what each package failed, what of that a
  person accepted, and the reports to list.
- **A missing fact fails**, as does a release date without a time zone or in
  the future. When OSV gives no complete answer, every package fails, and the
  reports it gave before still count.
- **A package OSV cannot look up**, as it has no exact version, always fails the
  check of OSV, and the others are still asked about.
- **`known_reports`** asks OSV about exact versions and returns reports, or
  raises. It never returns part of them: a result count that differs, a page
  that cannot be read, or a report that cannot be fetched is an error.
- **What OSV receives** is ecosystems, package names, and versions, from
  Wonka's own process and never from an agent or the sandbox.
- **What OSV sends is untrusted.** An ID must match a strict pattern before it
  goes into a URL or a message. Redirects are not followed, answers have a
  size limit, and the whole check has a time limit. Of a report only its IDs,
  type, and severity are kept, never its text, and withdrawn ones are dropped.
- **Aliases** are one report, also when only one side names the other, so an
  exemption covers all its IDs. One of them marking malware marks them all.
- **Severity** is the highest that a report's database gives, or else that of
  its CVSS v3 vectors. It is unknown when there is neither, or when a vector
  cannot be read, and unknown refuses.
- **An exemption** accepts one failure, of one check or report, for one exact
  package, its source and hashes included, in one issue. `Check` holds the words; none has a hyphen, and every
  report ID has one. One given for a vulnerability does not cover the same report once
  it marks malware. Any failure can be accepted, and only by name.

### Approving new packages

A plan may ask for packages under `## Dependencies`. `RESOLVERS` maps a
toolchain to the function that resolves them, and each toolchain Wonka has
defaults for has one.

- **The request.** `wonka.plan.dependencies` reads the section strictly, when
  the plan is written and again at each run. Only a plain registry name, or a
  Go module path, with a version range, or for Go an exact version, passes. It also refuses a
  toolchain with install commands of its own, and any request
  while `[dependencies]` `new_packages` is `never`. The planning prompt says the same,
  but nothing relies on it.
- **The resolver** gets a reader of the base branch's files, the requests, and
  an empty folder beside the clone that is removed afterwards, also after an
  error. It returns new texts of the manifest and lock file with the registry's facts
  on each new package. It may change no other file and no setting.
- **Python's resolver** copies the manifests, lock files, and uv settings of
  the base branch into that folder, never anything from the clone, and runs
  `uv add --no-sync --no-build` there with the image, network, limits, and lack
  of credentials of an install. `--no-build` also refuses the repository's own
  projects. Only names and ranges of a strict form follow `--`.
- **A computed version.** uv would build a project whose `dynamic` holds
  `version`. So the copy of each such project gets a fixed placeholder version,
  in its manifest and in `uv.lock`, and both are put back before anything is
  compared. A placeholder that is left is an error.
- **A package without a wheel** cannot be locked under `--no-build`, even when
  uv knows what it needs. `--no-binary-package` lifts that for its name, and a
  `dependency-metadata` entry for every version of it answers what uv would
  build it for, so nothing is built. For one the base branch locks, a second
  entry gives what the lock file says it needs, at the locked versions. For a
  new one the entry says it needs nothing, the package has `needs_build` set,
  and nothing can approve the incomplete list. The entries are then removed
  from the copy and from what uv noted in the lock file, and `uv lock --check`
  must still pass.
- **An accepted build** runs apart from that, as `uv pip install --no-deps
  --require-hashes --only-binary=:all: --no-binary=<name>` in an emptied
  folder: that version and hash alone is built, and a build requirement without
  a wheel fails. Only the metadata it leaves is read, and the list is resolved
  again with it. `settle` allows it for a `Package.digest` only when a person
  accepted every check the package fails, OSV's answer of that same run
  included.
- **Age while resolving.** `--exclude-newer` keeps uv to versions old enough,
  with the locked packages that are newer exempt, since uv would downgrade
  them. A second `uv lock` removes the cutoff uv records, so the project's own
  `uv lock --check` passes. When the cutoff leaves no answer, uv runs again
  without it, and the age check decides.
- **Whether a package has a wheel** is uv's answer for the image, from `uv sync
  --dry-run --no-build` with the new lock file, which installs nothing.
- **PyPI's facts** are asked by Wonka's own process, like OSV's, and never
  taken from the lock file: a package's hash counts as verified only when PyPI
  lists each pinned file with that hash, and its date is that of its newest
  pinned file. No answer is an unknown fact, which fails its check.
- **Node's resolver** copies the manifests, the lock file, and each `.npmrc` the
  same way, and runs `npm install --package-lock-only --ignore-scripts` with
  `--before`, again without it when that leaves no answer. npm keeps locked
  packages that are newer than the limit. `--lockfile-version` keeps the lock
  file's version.
- **An `.npmrc` may hold a token.** Wonka passes the file on but no variable it
  names, and shows or logs nothing npm prints: an error holds npm's code and
  the names and ranges of conflicting peers, each of a strict form.
- **npm's facts** come from two documents: a version's manifest gives its
  hashes, address, and scripts, and only the whole package's, up to 128 MiB,
  the time of each version. Only the times of the second are kept as it is
  read. A SHA-1 alone verifies nothing. Packages whose address is elsewhere
  are not named to the registry.
- **Whether a Node package runs code** joins the lock file's `hasInstallScript`
  with the registry's manifest: its install scripts, or a `binding.gyp`, which
  npm builds without one. Either "yes" counts, and only two "no"s mean no. The
  manifest is the publisher's own word, which nothing compares with the archive.
- **Go's resolver** copies `go.mod`, `go.sum`, and the `go.mod` of each local
  replacement, and runs `go get -d`, `go mod download all`, and `go list -deps` on
  every package of the requested modules. What these need and `go.mod` lacks is
  added by another round, or the offline tests would change `go.mod` once an
  agent imports such a package.
- **Go's environment** is set by `env` in the command, over any of the image:
  the public proxy without `direct`, the public checksum database with no
  module exempt, no version control, and `GOTOOLCHAIN=local`. `GOENV=off` drops
  Go's own settings file, and a project has no file that sets these.
- **Go's facts** do not rest on what `go` verified. Wonka reads each module's
  record from `sum.golang.org` itself, over HTTPS and without checking the log's
  signature, and compares its hashes with those of `go.sum`.
- **A Go version's age** comes from that log too, which numbers versions in the
  order it first saw them. `index.golang.org` names versions the proxy first saw
  at a given time; the log's numbers of a few tell where `min_age_days` begins, and
  a search by days dates a version after it. The index cannot be asked for
  one module.
- **A retracted Go version** is one in a `retract` line of the `go.mod` of the
  module's newest version.
- **Rust's resolver** copies `Cargo.lock` and the manifests of the folder, its
  workspace's packages, and each local dependency. cargo refuses a package
  without code, so each gets empty files at the places its manifest names. It runs
  `cargo add --package=<name>`, then `cargo update --workspace`, then
  `cargo update --precise` for a requested crate that is too new. None of
  these compiles anything.
- **A workspace's member patterns** need the names of folders. So the reader of
  a commit answers a path that ends in `/` with the names of the folders in it.
- **cargo's configuration** can name programs to run, logins, and other sources.
  Only the addresses of other registries are passed on, in a file Wonka writes,
  and what would change where crates come from is an error. `CARGO_HOME` is a
  fresh folder of the container, not the shared one, which an issue's tests can
  write to. `RUSTUP_AUTO_INSTALL=0` and the image's own toolchain keep rustup
  from fetching another.
- **What cargo prints** may hold a login from an address, so it is not logged,
  and an error holds only reasons of a strict form.
- **crates.io's facts** come from its index, which gives a version's date, SHA-256,
  and whether it is yanked, and from its archives, its two hosts without a
  limit on requests. A checksum counts as verified only when the lock file, the
  index, and the archive itself agree.
- **Whether a crate runs code** is read in that verified archive, in memory and
  with limits on its size: a `build.rs` or `package.build`, or `proc-macro` in
  `[lib]`. An archive that cannot be read leaves it unknown.
- **What is new** is computed from the two lock files with the readers of the
  lock file rule, and facts that do not cover exactly those packages are an
  error.
- **The order.** `apply.dependencies.settle` runs before any install, and
  while the issue waits before any model call. The baseline then tests the
  base branch's packages, `write` puts the approved files in the clone, and
  `install`, the one way `apply` installs, fetches them.
- **The log's `dependencies`** holds the list, its facts and reports, digests of
  the base files it came from and of the resolved files, the place of its
  approval in `decisions`, and since when the status comment shows it with
  which failures. The resolved texts
  are in `dependencies.json` beside the clone, and one that does not match its
  digest is resolved again.
- **A rerun while waiting** asks OSV again but resolves again only when the
  requests or the base files changed, a registry had not answered, or a person
  accepted a build. The same packages keep their approval; any other list has
  none.
- **Approval without a person.** With `new_packages` as `auto`, `settle` approves
  a list in which nothing fails that a person has not accepted, and goes on in
  the same run. It needs OSV's answer from that same moment. The approval binds
  like a person's, and ends when the operator sets `ask`.
- **An approval is bound to what its author could see.** `/wonka allow` counts
  only if the comment was created after the status comment showed the current
  list in full, both by GitHub's clock, and names only failures shown there. A list that does not fit in a comment
  is never marked as shown.
- **The log's `decisions`** keeps every accepted `/wonka allow` and every
  approval without a person: who, or nobody, when, the list, and the
  exemptions. It outlasts a new plan, so exemptions do, while the approval goes
  with the work a new plan replaces.
- **The repeated check.** `install` asks OSV about the approved packages
  before each install, and not at all without any. A failure nobody accepted
  takes the approval back and stops the issue. No answer only suspends it,
  until OSV answers or a person accepts `no_osv`.
- **What is shown** comes from registries, OSV, and the plan, so each value is
  in a code span it cannot leave, and no description or advisory is kept.
- **The pull request** lists the packages between two hidden markers, and a
  later exemption rewrites that part.

### The baseline

Before changing a clone that does not differ from its base, Wonka runs the full
test suite. A failure stops the command, so rounds are never spent on failures
the work did not cause. A pass records a hash of the base branch's files, so
later issues on the same base skip the run. An issue carrying the
`wk-base-broken` marker label skips it, since the base branch's own failure
would only stop the issue.

### Resolving conflicts

An agent resolves conflicts one stop at a time: each commit of a rebase, or the
single stop of a merge. It only edits files, while Wonka runs every git
command. It is told which side of the markers is which, since a merge orders
them the opposite way from a rebase, and what each side meant to do. Its request
carries each conflict with the lines around it, and of a rebase's commit only the
list of files and its changes to the conflicted ones. It cannot run commands,
because the tests run right after the update. When both sides cannot hold, the
base branch's behavior wins.

A file one side deleted and the other changed holds no markers, and git leaves
the changed copy in the clone, so it would pass the check and come back. Wonka
reads these from the index and removes them before the agent starts. The request
names them, so the agent only carries their changes to where the content moved.

A stop that still holds markers gets another attempt, up to the rounds limit;
after the last, the update is aborted and the run fails. The tests and review
then check the merged result, with no implementation agent. When both pass the
branch is pushed; otherwise the rounds start, to fix what the update broke, with
the full review.

That first review is narrowed for work whose criteria were all met, when the
agent wrote only to the files that conflicted: it gets the earlier verdicts, the
rebase's `git range-diff`, and the conflicted files' diff, in place of the whole
change and the audit log, since most of a conflict run's tokens went to reviewing
what had not changed. A change on the base branch that contradicts the work
without touching the same lines is left to the tests, and to a later full review.

Work that stopped unfinished is treated differently: when its tests pass after
the update, it is pushed with no rounds, since the rounds would only fail again
on the same unmet criteria.

### The rounds

A run is up to a limited number of rounds, each a new conversation. The audit
log and the clone carry the state between them.

1. **Implement.** An agent changes the clone, told why this round runs. One
   that reaches its step or time limit keeps its changes, and a separate model
   call writes its report from the conversation so far.
2. **Test.** The full suite runs. A failure starts the next round without a
   review, since the round fails whatever the review finds.
3. **Review.** A separate agent, with its own prompt and model and only
   read-only tools, records a verdict on each acceptance criterion. It treats
   the audit log as a guide to where to look, not as evidence. An unmet
   criterion starts the next round.

Besides the plan's criteria, the review always judges the security rules,
the repository's guidelines and review lessons when it has them, and, when the
diff changes persisted data, that each change has its migration. A criterion
with no verdict counts as unmet, so a review cannot pass by saying nothing.

**Stalling.** A round that fails without changing any file ends the rounds,
since more would most likely fail the same way, as does one criterion unmet in
three rounds of a run, or a failed round that tries again to change a workflow
file. A review that recorded no verdict does not count toward the three. Work that has something to show
is published as a draft, so a person sees it, as is a resumed run that does not
finish; with nothing to show, the run fails. Once a run, a round that changed
no file gets one more round first, because it may have described changes instead of making them, or
run out of steps while still reading.

**Cancelling.** Wonka notices a new `/wonka cancel` between rounds and before
committing or pushing, by comparing comments with a snapshot taken at the
start, which avoids relying on any clock.

### Commit and refactor

Once the tests pass and every criterion is met, a model writes the commit
message, or the pull request's title and description for the first commit. An
answer that does not meet the rules for a subject line is replaced by a fixed
one, so bad output cannot block the work.

A refactor agent then gets one attempt at the code the change added. It may not
change behavior or what a test asserts. Its changes are kept only when the
tests and review still pass, and otherwise discarded. That review sees the
refactor's diff and the earlier verdicts, not the whole change and the audit
log, and looks again only at what the refactor touched. It never fails the run,
and it does not run when the work only addresses comments, checks, or
conflicts.

### Publish

A push that only adds commits is a plain one. A push after rewriting history is
forced only if the remote is still at the commit Wonka last saw, so someone
else's push is never overwritten. The first push opens the pull request, and a
pull request replacing an earlier one closes it.

A round in a run where no agent changed a file still runs the tests, but does not
repeat the review that passed the same plan. It keeps those verdicts when the files
match what that review saw, and otherwise reviews only the difference, such as what
a rebase brought. A changed plan, a failed review, or a difference too long to show
gets the full review. Merging treats kept verdicts as the review they came from,
since the files and plan are the ones it judged.

Before a run, one model call may amend the plan's acceptance criteria for
comments of people with a trusted role, never bots, and for an edit to the
issue's body. Wonka writes the change, not an agent, so the implementation
cannot weaken what judges it; the plan's stored hash follows, so this does not
count as an edit. A plan with `## Amended criteria` is never merged by Wonka.

- Planning stores the issue body's hash as `issue_sha256` in the log. A log
  without one, from a plan made before Wonka kept it, takes the body's hash at
  its next apply, so only later edits reach the amendment.
- When the body's hash differs, the amendment request carries the current body
  beside the comments; otherwise its request is unchanged.
- The body is sent only when the issue's author has a trusted role, since the
  author may edit it; another author's edit is only marked as seen.
- `issue_sha256` takes the new hash once an open pull request got the amendment.
- A criterion about security is waived by a `drop` answer only when the request
  carried the edited body; on a comment's word alone it stays.
- `criteria_conflicts` in the log lists the criteria the amendment kept though
  the issue or a trusted comment contradicts them: refused ones, and those of a
  change too large to make. A new plan clears it.
- When the review fails one of them, the unfinished notice lists it apart from
  the work still to do and suggests `/wonka plan`.

After addressing comments, one model call answers each comment. A file thread
gets one reply, to its newest comment, however many new comments it has; the
others share one conversation comment. When the run pushed no new commit,
every reply counts as declined and none may open with `**Done.**`. Every
reply carries a hidden marker, so Wonka never reads it back as a comment.
Threads are then resolved as configured. A reply that fails is printed and the
run goes on.

### Drafts and merging

By default a pull request stays a draft until its checks pass, and the other
draft settings leave its state alone. Green is never judged in the call that
pushed, since CI may not have registered its checks yet, and a
token that cannot see checks never sees them pass. A commit with no checks is
judged from the run's log rather than counting as green, by the rules in
`GUIDE.md`. Wonka compares the pull request's state with the
one it last gave it, so a person's change is noticed and respected from then
on.

The first time it marks a draft ready, Wonka folds its commits into one, unless
that is turned off or someone else wrote one of them. It does not wait for new
checks, since the files are the ones that passed; a clone whose files differ
from them is not folded.

Merging, when configured (including `yolo` mode via `[github] auto_merge = "yolo"` or `wonka work --yolo`), needs that default draft setting, and happens on a
later call that finds the pull request ready and green, under the conditions
the user guide lists. In `yolo` mode, size limits and `## For a person` restrictions are bypassed. The merge is pinned to the commit whose checks passed, so
GitHub refuses it once the branch has moved. A refusal is remembered, and no
later call tries again.

A base branch whose ruleset requires a merge queue cannot be merged into
directly, so Wonka asks GitHub's GraphQL API whether it has one
(`mergeQueue`), and if so adds the pull request with `enqueuePullRequest`,
pinned to the checked head. Joining the queue is not merging: the queue checks
the pull request merged into the latest base branch, on a temporary branch,
and may take it out again. The log keeps the heads queued and each removal.
While the log says queued, a call reads `mergeQueueEntry` before touching the
clone and ends there if it still waits; a merge is noticed, as any outside
merge, by the pull request's state. A removal is read from the latest
`RemovedFromMergeQueueEvent`: a person's (`manual`, or a user as actor) is
theirs, a conflict or failed checks becomes the reason of the next run, which
first tests the updated branch with no agent, and anything else queues the
same head again, at most twice per head. A host that cannot say whether the
branch has a queue gets the direct merge.

The merge also waits while the base branch's latest commit has a failed check,
or while its checks cannot be read. That is judged from the base branch's own
commit, never from the marker issue, which only spares its issue the baseline.
The wait is a reason like any other blocker, so nothing is remembered as
refused, and a later call merges once the branch is green.

## Lessons

Each repository has implementation lessons and review lessons, kept in the
store, outside the clone. Agents that write code read both, and the
review agent reads the review lessons.

**Learning.** After a run publishes, one model call per kind looks at that run
and the unpublished runs before it, because a run whose rounds ran out shows
what blocked it but not what fixed it. Failed rounds and checks teach
implementation lessons; people's comments teach review lessons, and bots' teach
nothing. Only well-formed lines that say something new are kept, and the store
reads and appends them in one step, so concurrent runs lose nothing.

Work that stopped unfinished teaches nothing when it stops, since no one yet
knows whether it was any good. It is learned from once a person merges it.

**Compiling.** A full kind has its older lessons rewritten into fewer by one
model call. The store accepts the result only if the lessons have not changed
meanwhile, and archives the ones it replaced in the same step.

## Working on many issues

`work` keeps no state of its own: what each issue needs comes from its log in
the store, so a call can be repeated at any time. A failed issue or repository does not
stop the others.

**Parallel issues.** `work --workers N` takes each issue's action on one of `N`
worker threads, so up to `N` issues run at once (1 by default, or the host's CPU count capped at 4 in `yolo` mode). In `yolo` mode (enabled via `--yolo` flag or `[github] auto_merge = "yolo"`), `max_open_pull_requests` is ignored and green pull requests of any size are squash-merged. The open
pull request limit is one reservation shared by the threads: an issue without
an open pull request reserves a place before its action starts and gives it
back when it ends, so together they never pass the limit. The reservation
lives in the command's process, so a `work` pass and a `serve` step running
together check the limit separately; the issue's lock, not the reservation, is
what keeps the two from acting on one issue at once.

**Choosing issues.** Listed repositories are read one by one. An organisation
is read with one search, which is capped and lags a new label by a few minutes,
so later issues simply wait for a later call. The label is the only filter, so
only people who can label issues decide what Wonka works on.

**Split issues.** The parent's stored plan is the only record of a split's
sub-issues: no log field or table is added. Each piece's heading is renamed
after its issue as soon as the issue exists, so a call that was interrupted
files only the rest. A piece becomes a sub-issue only after its blocked-by
links are in place, so one GitHub lists as a sub-issue never starts before the
pieces it waits for, and a filed piece missing from that list is linked again.

- A sub-issue is recognised by a workspace plan naming it, never by its own
  text, which anyone could write; so only Wonka's filing makes an issue one,
  and a person still decides what Wonka works on by labelling the parent.
- The label check before each step follows a sub-issue to its parent through
  that plan and ignores the sub-issue's own label, so taking the label off the
  parent stops its sub-issues.
- The parent's status reads each sub-issue's state from GitHub and its pull
  request from the sub-issue's own log.
- `/wonka plan` is refused on a parent once a piece is filed, since a new plan
  would leave the filed sub-issues without a parent plan naming them.

**Which repository an issue changes** is chosen once, when its log starts, and
kept, so changing labels later cannot move work a clone, branch, or pull
request already holds. A branch in another repository than its issue's is named
after the issue's repository, so it never collides with that repository's own
branches.

**A split's branches** are named after the parent, so one split reads as one
change across repositories (`branch_naming` in `targets.py`):
- A sub-issue's branch always names the parent's repository, even in that
  repository, so it never reads as the parent's own branch there.
- Pieces sharing a repository carry their number among them, in the
  `## Split`'s order, before the slug, so a slug ending in a number is not
  read as one.
- `branch_issue` reads such a branch as the parent, then the parent's
  stored plan gives the sub-issue: the piece filed for the delivery's
  repository, picked by the piece number when several share it. A parent
  that filed nothing there keeps the branch as its own.
- Webhooks, the open pull request limit and `clean` therefore count each pull
  request against its own sub-issue; `clean` reads it from the sub-issue's
  log, which is its own workspace.
- A sub-issue's pull request is written from its own plan. `apply/split_links.py`
  rewrites any closing keyword for the parent as `Part of <parent>` and lists
  the pull requests its siblings' logs record.

**Skipping.** An issue waits while a blocker is open, and when the open pull
request limit is reached. Blockers are read only for issues GitHub says have
some, to save requests. The `[github]` `label` is re-read right before each
step, so an issue whose label was taken off after listing or queuing is
skipped.

**One issue's action.** Holding the issue's lock throughout, `work` carries out
new commands, decides the next action from the log, and shows the outcome on
the issue. It plans an issue that has no plan, and otherwise runs `apply`,
which decides whether there is anything to do. Three situations stop it first:
a cancelled issue, a plan that is not to be carried out, and work that stopped
unfinished, which waits for a person. In that last case, only a person's new
comment resumes it, so bots, CI, and conflicts spend nothing.

**Budgets.** A run checks its repository's daily token budget at every round
boundary, once it has saved what the issue used so far. A repository at its daily limit starts no new
step that day, and a running step ends at its next round boundary with the
`BUDGET` outcome. The first call after midnight UTC goes on without a command.
A final round can overshoot the limit, since the check runs only at round
boundaries.

A `/wonka plan` after unfinished work gives the planner the old plan and what
stopped it, so the new plan avoids it, and starts the work on a fresh branch.
The log keeps the earlier work's fields under `superseded_work` until the new
pull request closes its pull request. A new plan with nothing to code keeps
the open pull request, or takes the superseded work back, so no open pull
request of Wonka's goes unread.

**Status.** One comment per issue is edited in place, and labels follow the
situation. Since editing notifies no one, a situation that needs a person also
posts a new comment linking to the status comment, once for each thing asked,
unless the status comment was just posted on the issue. On a pull request the
notice repeats what to do, since the status comment is not there. The labels Wonka put on are
recorded, so only a change costs requests and the issue's labels are never
read. A failed write is printed and the work goes on.
- The log's `waiting` field records why an issue waits for a person: its
  situation, the status comment's phase and next step, and `since`, when
  `work` first left it in that situation.
- It is set in exactly the situations that put the `stuck` label on, even
  when GitHub refuses the label, and set to null by any other situation.
- `since` stays while the situation stays; another waiting situation starts
  it again.

**Failures.** A failure concerning one issue, such as a git error, a failing
baseline, or a model timeout, moves on to the next issue. Model errors such as
a rejected key would fail every issue, so they start no further issue, let the
ones already running end, and stop the command.

## Webhooks

`serve` is a small standard-library HTTP server with one routing thread, a
queue, and a few worker threads.

GitHub drops a delivery it waits more than ten seconds for, while routing one
can call GitHub several times. So the request thread only checks the
signature, before anything else is read, and parses the JSON, then hands the
delivery to the routing thread: it answers 401 for a missing or wrong
signature, 400 for a body that is not JSON, and 202 for everything else,
without calling GitHub or reading a workspace. The routing thread takes the
deliveries one at a time in the order they came; a failure there is printed
and never stops the thread. A `GitError` is retried with a doubling delay a
fixed number of times, then the delivery is dropped; an unreadable payload or
any other failure drops it at once. A base-branch delivery whose checks cannot
be read is retried too, but one whose report to the marker issue fails is not,
since what it wrote before the failure would be written twice.

**Delivery store.** Before the 202, the request thread writes the delivery
(its event and payload) to `serve_deliveries/pending/` under the workspace
root, one file per delivery, named by a received-order number and its
`X-GitHub-Delivery` id, written to a temporary file, synced, and renamed into
place. The folder's name has an underscore, which no GitHub owner has, so it
never mistakes an issue folder. An id that is not a GUID is replaced by its
hash, so a header never names a path. Each waiting action in the queue
remembers the deliveries that wait on it; when a delivery's last action
finishes, or right after routing when it queued none, its file is removed and
its id joins `completed.json`, the last thousand finished ids. A delivery
whose id is stored or finished starts nothing. At start, `serve` puts the
stored deliveries on the routing queue, in order, before it listens, so an
action a crash cut short is routed and started again; it resumes from the
issue's log as a `work` step does. Only one `serve` may use a workspace.

**Shutdown.** `SIGTERM` and `SIGINT` set the receiver stopping: new
deliveries get 503 and store nothing, the routing thread stops, and workers
take no new action. `server.shutdown()` runs on its own thread, since it
deadlocks on the thread that serves. The main thread then waits up to
`[serve]` `shutdown_seconds` for the running actions and exits 0; an action
still running is abandoned with its daemon thread, and its deliveries stay
stored. `wonka-serve.service` sets `KillMode=mixed`, so systemd's `SIGTERM`
reaches only `serve` and not the sandbox and tools its actions run.

**A newer schema.** An action or routing that raises `SchemaChangedError`
stops `serve` as a signal does, keeps its deliveries stored, and makes `serve`
exit 1, so systemd's `Restart=on-failure` starts it again on the new version,
which routes the stored deliveries again.

The router works out which issues the event concerns, using as little of the
payload as it can: a label, a comment, a pull request's branch, a finished
check or status, a closed pull request, or a push to the base branch. A
sub-issue Wonka filed counts as labelled; its own deliveries, except comments
and closed pull requests, also queue its parent, so the parent's status
follows. A sub-issue that is added starts, and one that closes queues its
parent and the pieces its plan says wait for it. Comments are left out because
a cancel in one would otherwise apply to the parent too.

A `pull_request` `closed` delivery from a branch under the prefix queues that
branch's issue alone. Its step reaches `apply`, whose first check records the
ending through `record_ending`, as **Pull request endings** says; a step that
stops before `apply`, such as one for an issue whose label is gone or that
waits for a blocker, leaves the ending to the next `work` pass.

A completed check suite or a final commit status on the base branch concerns
no issue at all, so it never reaches the queue. Before a delivery that concerns
no issue is dropped, `serve/base.py` checks that the suite completed or the
status finished on the base branch, reads that branch's latest commit and its
checks itself, and writes the marker issue outside the queue. The commit in
the payload decides nothing, so a suite for an older commit changes nothing,
and neither does a commit without checks. No model runs and no CI log is read:
the text lists each failing check with its run, and the pull request GitHub
associates with the commit.

**Pull request state.** Before routing, `serve/conditions.py` reads what a
`check_run`, `check_suite`, `status`, `pull_request_review`, or `pull_request`
delivery says of a pull request on a branch under the prefix, and
`Store.learn_pull_request` keeps it for the issue whose log records that pull
request, or none.
- Checks are passing, failing, or pending; review approved, changes
  requested, or none; mergeability clean, conflict, or unknown.
- A delivery tells of one check, so a passing one never clears a failing
  one; a check that starts again, or a new head, does.
- `wonka clean` replaces the state with what GitHub answers for each open
  pull request: its checks on the head commit, each reviewer's latest
  verdict, and its mergeability.

The queue holds each issue once, so a burst of comments starts one action, and
an issue that arrives while its action runs gets exactly one more. No issue
runs twice at once. Each action is one issue of `work`, and any failure is
printed, so the server goes on.

A cancel jumps the queue: it removes the issue's waiting action and
acknowledges the hold, without starting a run. The deliveries that waited on
the removed action then wait on the acknowledgement. A running action notices the
cancel by itself.

Issues that change one repository share its lessons and baseline. Each lesson
write is atomic in the store, and a baseline saved by another issue meanwhile
only runs the tests again. The pull
request limit is checked when an action starts, so actions that start together
may overshoot it.

**Liveness.** A failure is caught inside the routing and worker threads, but
anything that still ends one leaves the server answering 202 while nothing is
routed or taken. So the queue and the receiver keep the threads they start,
and `GET /healthz` answers 200 only while the routing thread and every worker
thread are alive and `serve` is not shutting down, and 503 otherwise,
including before they start. Any other
`GET` path gets 404. The units in `deploy/` restart `serve` only when it
exits, so acting on a 503 is left to whatever watches `/healthz`.

## Supporting commands

**`status`** reads only local logs, and never builds a GitHub client or a
model, so it works offline. It starts no sandbox work and removes no container,
leaving the leftover ones that the Code under test section describes to
`clean`. An unreadable log is named on its line and does not stop the others. Its
token columns come from the same counter the budget checks use, so both report
one number for each issue.

**Pull request endings.** `apply/ending.py`'s `record_ending` is the one way
an issue's pull request is recorded merged or closed, always under the issue's
hold; it imports no model SDK.

- It reads the state from GitHub. A merge is recorded with its merged profile
  once its unfinished work is learned from, or not at all, so a later call
  tries again; a close is recorded once and read again, since a reopen
  returns the issue to `pr_open`; an open one changes nothing.
- As the ending is recorded, after the merge's lessons, it writes the issue's
  history rows. A failure there is logged with the issue's URL and never
  undoes the ending; rows are upserted on repository, number, and model.
- A merge closes the issue when GitHub left it open, once per merge.
- Wonka's own merge records its status and profile as it merges, then learns
  and writes the rows through `record_merge` in the same call.
- Callers: `apply`'s first check, so `serve`'s step for a `pull_request`
  `closed` delivery; each `work` pass; and `clean`, as a last resort.
- A `work` pass first reads `Store.unfinished_pull_requests`, the issues
  whose log records a pull request but no ending, through the
  `issues_unfinished` index. It groups them by the repository the pull
  request is in, lists that repository's open pull requests once through
  `InReview`, which the pass's steps reuse, and records the ending of those
  no longer listed. A pull request still open costs no other call, and an
  issue a step holds is left to that step or the next pass.
- `clean` and a `work` pass record an ending they notice without moving the
  log's `updated_at`: noticing it is no progress on the issue.

**`clean`** records an issue as finished only when GitHub says its pull
request is merged or closed, through `record_ending`, holding the issue's lock
throughout, so a lookup failure never deletes anything. Before it walks the
store's issues, it clears the sandbox containers that the Code under test
section calls leftover. A merge whose lessons fail keeps the clone, so the
next call can try again.

**Retention.** `clean/retention.py` decides what of a finished issue is due
under `[retention]` and deletes it, and nothing else does:

- `expiry` reads only a finished issue's log and the store's `finished_at`;
  an unfinished issue has nothing due, whatever its age.
- `expire` runs under the caller's hold, and deletes the issue's folder before
  its records, so a folder that cannot be deleted keeps the records that let
  `clean` find it again.
- `expire` writes no history: the rows were written as the ending was
  recorded, so every way an issue's records go keeps them for `estimate`.
- A repository's shared caches go once its folder holds nothing else and no
  other issue of it is held, as that issue's step may be about to install.
- The finishing step: `apply` and `work`'s step, which `serve` runs too, call
  `finish` last, still holding the issue, once the status comment is posted,
  so nothing reads the log after it is forgotten.
- `clean`'s retention pass reads the log again under the hold, then forgets
  lessons and database copies, and sweeps caches left without clones, all
  through `Store` operations; no command deletes a row or opens the database.
- `lessons = false` is read in `Lessons.section`, the one place lessons reach
  a prompt, and at the start of `learn` and `learn_merged`.
**`estimate`** writes nothing, and works in two phases on the history rows
recorded with each ending, as **Pull request endings** says:

1. **Size.** Each open issue in scope takes its stored plan's size, or one
   from a sizing-only call of the `plan` role's model on the issue's text,
   whose system prompt is `prompts/size.md` followed by `plan.md`'s
   `## Category` rules, so the planner's rules stay the one source. Nothing is
   kept, and the planner is unchanged. A split counts as its unfiled pieces.
   The toolchain comes from the folders the plan names, read from GitHub's
   tree, else from GitHub's main language.
2. **Estimate.** Each figure comes from the newest 1,000 merged rows of the
   same planned size, model, and toolchain: the project's when they hold
   five, else the owner's, else the built-in table in `figures.py`. `History`
   reads each key and source once per estimate, the owner's only when the
   project's fall short. Issues are scheduled over their
   open "blocked by" links, holding a worker only for Wonka's working time,
   once with median times and once with 80th percentiles.

**`setup`** is the guided first run, with menus on a terminal and plain
questions otherwise. It changes settings one line at a time, keeping every
other line and comment, and validates the result before replacing the file.
Keys never reach standard output.

**`doctor`** runs independent checks, collecting every failure rather than
stopping at the first. Unlike other commands, it reports config problems
instead of stopping on them, and it redacts the credentials Wonka can recognize
from everything it prints. A model check offers a tool without forcing it, as the agents do,
and passes only when the model calls it. Writes are judged without writing:
whether issues, sub-issues, and blocked-by links can be created comes from the
repository's settings and the role GitHub shows for a user's token, or the
permissions of an App's installation token.

## Agents and tools

An agent is a model with a role, a prompt, and a set of tools. Its progress and
usage are saved after each step, even when it ends with an error.

**Two limits.** Each role has a step limit, and each agent a time limit, which
also stops a model that keeps answering and a server that only keeps the
connection alive. Both end the same way, so callers treat running out of time
as running out of steps, and the conversation so far is kept for a report.
Agents are told their limit, so they can save their last turns for their checks
and report. A tool call is not interrupted: commands have their own timeout.

**Cut-off answers.** An answer that ended at the model's output limit is
rejected before any tool call in it runs. Such an answer is what a model that
loops leaves, and a tool call cut short may otherwise read as the agent's final
answer.

**Which tools.** Planning and review only read, and the review also records
verdicts. The rebase agent also edits files, and the implementation and refactor
agents also edit files and run commands. The implementation agent may also ask
for a `bug` or `question` issue to be opened for later. The small tasks, such as triage, plan amendments, commit messages, and replies,
are single model calls with no tools.

**One call at a time.** The tool calls a model asks for in one turn run one
after another, in the order it listed them. They share one clone, so each must
see what the one before it did, and a command must test the edits before it.

**Limited results.** What one tool call returns is limited, and every cut says
so, so a large file or a verbose test run cannot fill an agent's context. A
call that is refused or fails returns a message instead of raising, so one
wrong path does not end the run.

**Old results cleared.** Every model request resends the whole conversation.
Once a request passes about 80,000 tokens, the oldest tool results are replaced
with a note that says they were removed and can be fetched again, until the
request is back under about 30,000. The last four results and any the model
has not seen yet stay whole, and so do short ones, such as a recorded verdict.
Tool calls keep their arguments. Clearing comes in these rare batches, not one
result a turn, because a provider's prompt cache only reuses an unchanged start
of the request; between batches each request starts with the one before it.
Only the requests change: the conversation an agent leaves for a report keeps
every result.

## Security boundaries

Wonka merges a pull request without a person only when configured to (or in `yolo` mode), on the
conditions the user guide lists.

### Prompts and untrusted text

Prompts are packaged files. A user may replace them from their own folder, but
never from a cloned repository, and the security rules before every prompt can
never be replaced.

Every piece of text Wonka did not write reaches a model inside one of a fixed
set of tags, with any such tag inside the text escaped, so the text can neither
close its fence nor forge another one, such as a maintainer's comment. That
covers issues, comments, CI output, plans, reports, the audit log, lessons, and
repository files. Two kinds need more:

- **Guidelines** are the repository's own files. They are read only from fixed
  paths and steer only how code, tests, documentation, and commit messages
  are written.
- **Repository files read on the host**, the guidelines, skills, pull request
  and issue templates, conflicted files, the files that pick a toolchain's
  image version and Node's scripts, and those an install's fingerprint
  hashes, are opened one name at a time below the clone without following a
  link. A link anywhere on the way, even one that stays inside the clone,
  skips the file, and so does a link swapped in while it is opened. A Node
  folder whose `package.json` is skipped this way is an error.
- **`.wonka.yaml`** is the one file that changes how Wonka acts, so it is
  read only from the default branch's commit as fetched, through git, never
  from the clone's files or a branch Wonka or a pull request changes: a pull
  request cannot change the settings that merge it. A link, or a file over
  64 KiB, is refused unread, and it is parsed with YAML's safe loader. It may
  set only how Wonka treats the repository's code; what spends the operator's
  money or time, decides whom Wonka trusts, or names the operator's paths and
  credentials is an error there. `auto_merge` may only be lowered, roles only
  pick among the operator's profiles, and an image, which decides what
  Podman pulls and runs, must match a pattern the operator allows, checked
  again once the folder's version is filled in. A file with any error applies
  not at all.
- **Lessons** outlive their issue and reach every later issue of the
  repository. They are learned only from trusted people's comments and Wonka's
  own log, and may not concern credentials, the environment, the network, CI
  workflows, Wonka's tools, or its security rules. They live in the store, outside
  the clone, so no agent can write them, and `wonka lessons` shows them.

The security rules take precedence over all of that text. Code an agent plans,
writes, or runs must not touch credentials or the environment as a whole, read
or write outside the repository, delete in bulk, or weaken tests and CI, and a
plan step does not lift a rule. These rules steer the models; the tools do not
enforce them, which is why the limits below exist.

### Agent tools

- No agent has network, git, deployment, package-installation, or arbitrary
  filesystem tools.
- File paths must resolve within the clone. Path traversal, links that lead
  outside it, and excluded files such as `.env`, `.git`, and `.venv` are
  refused. Templates such as `.env.example` hold names, not values, so agents
  may use them.
- The editing tools refuse CI workflow files, the paths under
  `.github/workflows` that `git/protected.py` defines.
- Agents may run the repository's toolchain commands: each toolchain's test
  command and lint commands, in the folder the agent names, which for Python
  are pytest and Ruff, for Go are `go test ./...`, for Rust are
  `cargo test --workspace --locked` with any extra arguments, and for Node are `npm test`
  and `npm run lint` when `package.json` defines them, plus whatever the
  repository's section adds. A folder without a toolchain is refused. Ruff
  is limited to checking and formatting paths inside the toolchain's folder,
  since several of its other options read or write a path of the caller's
  choosing. A Go, Rust, or
  Node command runs as written, with the toolchain's test variables, so
  `npm install`, `npx`, `cargo install`, `cargo run`, and other scripts are refused.
- In a Rust folder, the tools also hide the `target` folder beside its
  `Cargo.lock`, which holds what cargo builds; a `target` elsewhere stays
  visible, since the name is common in other languages.
- A toolchain command checks the work, so it may change only files that
  differ from the last commit. Wonka compares `git status` before and after it, puts back
  any other file the command changed, such as one a formatter run on the
  whole repository rewrote, deletes any file it created, and tells the agent
  which. A guideline or skill command keeps its changes, since one may update a lock
  file or generate code.
- Agents may also run a command the guidelines write as code, except `git` and
  `gh`, at the root in the root toolchain's environment. The list is read before the agent starts, so an agent cannot permit a
  command by editing the guidelines in the same round, and locked dependencies
  stay as they are.
- A skill's `allowed-tools` permits commands the same way and with the same
  limits: `Bash(<command>)` that command, and `Bash(<prefix>:*)` any command
  whose words start with the prefix's and that has no shell syntax, so `&&`
  cannot add another. Other entries permit nothing. Skills are read from the
  clone with the guidelines, before the agent starts, and like them never
  through a link.
- The implementation agent's `open_issue` tool only records an issue in the
  run's log. Wonka opens it after the rounds, on the clone's own repository,
  with the credentials redacted from its body. A run opens a limited number,
  links an open issue of the same title instead of opening another, and adds
  the label that makes Wonka work an issue only to a bug, only with the
  operator's `[apply]` `work_filed_bugs`, which a repository cannot set. A
  filed issue's body ends with a marker, and a bug filed while working on a
  marked issue, or when that issue cannot be read, never gets the label, so
  text in a plan or comment starts at most one further issue.
- Commands never start a shell. Wonka carries out the shell syntax agents write
  most, joining with `&&` and keeping the last or first lines of the output,
  itself. Every joined command must be permitted on its own, and all are
  checked before the first runs. Anything else is refused.

### Code under test

The tool limits bound the agents, not the repository's code. Tests, dependency
installs, and the guidelines' and skills' commands run the clone's code, always in a
container, never on the host. What bounds that code:

- **Toolchain detection.** `toolchain.py` reads the clone's
  root and each top-level folder git does not ignore, or the folders
  `[repositories."<owner>/<repository>"]` lists, for `uv.lock`, `go.mod`,
  `Cargo.lock`, or `package-lock.json`, and returns one toolchain per folder that has one: its
  image and the install, test, and lint commands that run it, in that folder;
  a clone with no toolchain, or none with tests,
  stops the command before any model call. `apply` detects them again before
  each round's tests and installs a folder whose lock file the round added.
  GitHub's language count serves only a warning in `doctor` and planning,
  never the detection.
- **The image.** The root's `[repositories]` `image` wins over the
  `[toolchains.<name>]` keys of the config file, which win over the shipped
  ones. Its `{version}` becomes the version the folder's files declare, as
  the toolchain's version reader finds it (`go.mod` for Go; the `channel` of
  `rust-toolchain.toml` or `rust-toolchain` for Rust; `.nvmrc`,
  `.node-version`, or `engines.node` for Node; none for Python), or else
  `default_version`.
  Python's image has no Python, so a module always runs with the folder's
  `.venv/bin/python`, which links to the interpreter the install downloaded.
  The run log records the image of every step. `wonka clean` pulls each local
  tag of a configured or shipped image's repository again, since Podman keeps
  the copy of a tag it pulled first. Every toolchain has an image, and every such process
  starts in `environment.py`, which hands the toolchain's image and folder to
  the `sandbox` package, so no code path runs it on the host instead.
- **The container.** Each process runs in its own
  disposable `podman run` container, working in the toolchain's folder. The
  clone is mounted writable at its host path, or as an overlay whose writes
  are lost for a person's `wonka sandbox` session without `--write` or
  `--install`, with `.git` read-only, and only a short allowlist of
  environment variables, so no proxy setting either. It runs with
  `--cap-drop=all` and `--security-opt=no-new-privileges`: with
  `--userns=keep-id` every process, the install and the init process too,
  runs as the host user's uid, never as root, so no image needs a capability.
- **The runtime.** Podman's default OCI runtime shares the host's kernel, and
  `--userns=keep-id` maps the container's user to Wonka's, so an escape
  through the kernel or the runtime lands as the user that holds the GitHub
  App key and the model keys. `[sandbox]` `runtime`, such as `runsc` for
  gVisor, makes podman run every container under that runtime, with its
  global `--runtime` option; `doctor` asks `podman info` for it, then probes
  the image under it. Running the code as a separate unprivileged user
  instead of `keep-id` is not evaluated yet.
- **Mount sources.** Every folder a container mounts, the clone, its `.git`,
  and the caches, sits in the repository's folder, and Wonka refuses to start
  the container when a folder on the way down to one is a link. No container
  can change that path, since only the clones and caches are mounted and a
  clone's `.git` is itself a mount, so the check cannot be raced. A link
  below a mount, such as one an install leaves in a cache, resolves inside
  the container, never on the host.
- **The network.** There is none, except for the dependency install, which
  reaches the internet through pasta with neither the gateway nor Podman's
  guest address mapped to the host, so neither reaches the host's services,
  though another address of a host with several interfaces still does.
- **Labels and cleanup.** Every container that runs a clone's code carries the
  label `io.wonka.issue=<owner>/<repository>/<number>`, and a labelled
  container is removed once no process holds its issue, so a
  killed run or a reboot leaves nothing behind.
- **Resource limits.** A container is limited to 4 GB of memory and to the
  host's CPUs divided by `--workers` for `work` and by `[serve]` `workers` for
  `serve`, at least 2, so a runaway test cannot take the whole machine, and
  pytest-xdist starts one worker per CPU it may use. Podman stops the
  container at the command's timeout, even if Wonka has died.
- **Output.** `sandbox/output.py` reads podman's stdout and stderr as they
  come, both at once, so neither pipe fills and stalls the container, and
  keeps only each stream's first 64 KiB and last 256 KiB, with a line saying
  how much it left out, so a flood of output takes bounded memory. A timeout
  kills podman with what was kept. The clones and caches have no disk or
  inode budget yet.
- **Shared caches and Go.** The install also mounts caches that the
  repository's issues share, uv's, npm's, or Go's module and build caches, so
  a hostile install can reach later installs of that repository. A Go test
  reads those caches with `GOFLAGS=-mod=mod`, `GOPROXY=off`, and
  `GOTOOLCHAIN=local`, so it fetches neither a module nor a toolchain of its
  own. A Python install runs with `UV_PYTHON_DOWNLOADS=automatic`, so uv may
  download the Python the repository asks for into a `python` folder of the uv
  cache; every later command gets the whole uv cache read-only, never a
  folder inside it, so nothing an install leaves there chooses a host folder,
  with `UV_PYTHON_DOWNLOADS=never`, so the clone's `.venv` still resolves and
  no test can change an interpreter the next install reuses.
- **Workflow files.** The container can write every file of the clone, so
  Wonka checks the clone for a change under the protected paths, those the
  editing tools refuse, after each install, full test run, baseline run and
  agent command, before it stages anything, and before it commits, squashes,
  or pushes. It compares with git: the working tree against the last commit,
  new, changed, deleted and renamed files alike, and, before a commit or
  push, Wonka's own commits since the branch left the base branch. During a
  merge or rebase, a workflow that matches either side is git's, not the
  code's. A person's commit on the branch is theirs.
- **A protected change stops the issue.** Wonka does not undo it: the code
  that wrote it would run again, and the rest of what it wrote is just as
  suspect. The run fails with an error naming each path, before anything is
  staged, committed or pushed, and a resumed run checks the clone first, so it
  stops too until a person undoes the change. A toolchain test or lint command
  an agent runs is the exception, since Wonka already puts back every file it
  changes that the work had not. None of this relies on a model's review or on
  GitHub refusing the push.
- **Wonka in a container.** The optional image runs no repository code: its
  Podman client starts each sandbox on the host through the socket
  `CONTAINER_HOST` names, so the sandbox gets the same container, network,
  and limits as from a host install. That socket gives Wonka's container
  control of every container of the host user. `doctor` treats Wonka as in a
  container when `/run/.containerenv` (Podman's) or `/.dockerenv` (Docker's)
  exists, and fails the sandbox check there without `CONTAINER_HOST`.
- **Cargo.** A Rust install mounts a shared cargo home for `CARGO_HOME`, which
  holds the registry and git caches, while the image's
  `/usr/local/cargo/bin` stays on `PATH`. Later commands get that cache
  read-only, since a `config.toml` that the clone's code wrote there could have
  the next install run a program with a network. cargo reads what the install
  unpacked and needs no lock on a read-only home. They also get
  `CARGO_NET_OFFLINE=true`, and every command `RUSTUP_TOOLCHAIN` set to the
  `RUST_VERSION` the image's configuration names, read with
  `podman image inspect` (pulling a missing image first), since the official
  images install that one toolchain and rustup could not install another
  into the read-only image; an image without it leaves rustup to choose.
  `CARGO_BUILD_JOBS` is the container's CPU limit. Build scripts and
  procedural macros run code at build time, so a `cargo test` runs the
  dependencies' code as well as the clone's, in the same container.
- **npm.** `npm ci` runs the dependencies' lifecycle scripts with the
  install's network, as a uv install can run a package's build;
  `--ignore-scripts` would break native modules. Wonka commits with
  `git add --all` and npm, unlike uv in `.venv`, writes no `.gitignore` into
  `node_modules`, so a Node folder whose `node_modules` the clone does not
  ignore stops before any model call.

### Webhook deliveries

A signed payload is still untrusted. It only chooses which issues get an
action, which comment to read back from GitHub to recognise a cancel, and the
checks, review, and mergeability recorded for a pull request of an issue in
the store; of those, only enum values parsed from known fields are kept,
dated when `serve` learned them, never the payload's text. The
action reads everything else from GitHub, so a delivery cannot put text in
front of a model. A stored delivery read back after a restart is just as
untrusted. `GET /healthz` needs no signature, so its empty answer
says only whether the threads run and reveals no configuration. A branch named
after another repository's issue chooses it only when that issue's log already
records the branch's repository, so a branch anyone with push access creates
cannot lead Wonka to an issue it never took.

### Releases

One job builds the package and separate jobs only upload that same artifact, so
PyPI gets exactly the files TestPyPI got. Only the publishing jobs may
authenticate to PyPI, and they run no code from the repository. No token stays
in the build's git config. CI also builds and runs the package from the wheel
alone on every pull request, so a file missing from it, such as a prompt, fails
before a release.

The container image follows PyPI in `publish-images`, the only job that may
write packages. It builds `dockerfiles/wonka.Dockerfile` with only `dist/` as
its context, from the wheel the build job uploaded, so the image runs exactly
the files PyPI got. It fails before logging in when `wonka --version` in the
image does not print the tag's version, then pushes the version and `latest`
tags. CI builds the same image from a fresh wheel on every pull request and
runs `wonka`, `git`, `gh`, `uv`, and `podman` in it, with no login and no push.

## Errors and logging

Errors go to stderr. So do warnings on a terminal, or in a command whose output
is not a log. Progress and the result, a plan path or pull request URL,
go to stdout, the result last. Known failures become plain CLI errors that say
what to do; unexpected ones propagate without custom recovery. In `apply`,
running out of steps or time ends the round, not the command.

Each command logs only Wonka's own messages, so libraries stay quiet. The
default shows what changed and what is being worked on, and `--debug` adds every `git` and `gh`
command and tool call, without file contents.

The output of `work`, `serve`, and `clean` off a terminal is a log, as a timer,
cron, or a service manager runs them. `output.py` wraps stdout and stderr there,
so a `print`, a logged step, and an error all get the same header: time, level,
and the issue or repository the context is about, also on the threads of `serve`
and of an agent's tools. Text printed on stdout is `INFO` and on stderr `ERROR`;
a problem Wonka carries on from is printed with `print_warning`. `output.py` also
cuts long messages as it writes them, so code that prints never shortens its own,
and `work/unchanged.py` compares them whole. The output of every other command,
such as `--json`, is never stamped.

## Testing

The tests need no network, GitHub token, API key, or paid request:

- Models and agents are faked, and the agent runner is also exercised with a
  real agent driven by a scripted model.
- Git operations run against temporary local remotes.
- `gh` is replaced by canned responses, and any test that would run the real
  one fails, since it would use the developer's login.
- Podman is replaced by fake subprocess results, so no test starts a container.
- The tests use a config file in a temporary folder, and run from a folder
  without `.env`.

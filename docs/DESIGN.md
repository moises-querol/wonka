# Wonka: Design

This document explains how Wonka is built: its components, what each
command does, the state it keeps, and the limits placed on its agents. It is
written for contributors. What Wonka does for its users, and how to install,
configure, and run it, is in the
[README](https://github.com/moises-querol/wonka#readme) and the
[user guide](GUIDE.md).

**Contents**

- [Overview](#overview)
- [Technology](#technology)
- [Code layout](#code-layout)
- [Configuration and models](#configuration-and-models)
- [GitHub and git](#github-and-git)
- [Identity](#identity)
- [Workspace and state](#workspace-and-state)
- [`plan`](#plan)
- [`apply`](#apply)
- [Drafts](#drafts)
- [Lessons](#lessons)
- [`work`](#work)
- [`serve`](#serve)
- [`status` and `clean`](#status-and-clean)
- [`setup`](#setup)
- [`doctor`](#doctor)
- [Agents and tools](#agents-and-tools)
- [Security boundaries](#security-boundaries)
- [Error handling](#error-handling)
- [Logging](#logging)
- [Testing](#testing)

## Overview

Wonka turns a GitHub issue into a reviewed pull request. Two commands do the
work on one issue, `plan` and `apply`, and two more drive them for many:
`work` takes the next action on every labelled issue once, and `serve` on the
issues a webhook delivery concerns. `status`, `clean`, `setup`, and `doctor`
inspect, tidy, configure, and check an installation. The README says what
each command does for its user.

```text
          GitHub (issues, pull requests, checks, comments)
               ▲                              │
     git, gh   │                              │ webhooks
               │                              ▼
  ┌────────────┴───────────┐        ┌───────────────────┐
  │ wonka.git              │        │ serve             │
  │ Repository, GitHub     │        │ queue, workers    │
  └────────────▲───────────┘        └─────────┬─────────┘
               │                              │
  ┌────────────┴──────────────────────────────▼─────────┐
  │ plan · apply · work      (one issue at a time)      │
  │   agents ── tools ── the issue's clone              │
  └────────────┬────────────────────────────────────────┘
               ▼
     ~/.wonka/workspace: clone, plan.md, log.json, lessons
```

### Principles

- **Agents edit files; Wonka does everything else.** Planning, implementing,
  reviewing, refactoring, and resolving conflicts are LangChain tool-calling
  agents that work on a clone. Every git and GitHub operation is Wonka's own
  code, in one package.
- **State lives in files.** The clone, the issue's `log.json`, and the
  repository's lessons carry everything between calls. Agents keep no
  conversation between runs, so any call can resume where the last stopped.
- **One mechanism per job.** There is no custom tool dispatcher, output
  schema, LangChain graph, worktree, rollback, or sandbox.
- **Untrusted text stays fenced.** Issues, comments, CI output, and
  repository files reach a model only inside fixed tags, and never decide
  which tools or commands exist.

## Technology

| Concern | Choice |
| --- | --- |
| Language and agents | Python 3.11 and LangChain |
| Packaging and environments | uv |
| Tests | pytest |
| Lint and format | Ruff |
| Types | pyright in standard mode, for `src` and `tests` |
| Repositories and GitHub | git and the GitHub CLI (`gh`) |
| Configuration | TOML, read with the standard library's `tomllib` |
| Webhook server | The standard library's `http.server`, `hmac`, and `hashlib` |

The log's shape is described with `TypedDict`s in `workspace.py`, so a
misspelt key or a missing field fails the type check rather than a run.

## Code layout

```text
src/wonka/          # the package: the CLI, settings, models, agents, and workspace
  plan/ apply/ work/ serve/ status/ clean/ doctor/ setup/  # one package per command
  git/              # git and gh: clones, GitHub API, identity
  prompts/          # packaged prompts and the fencing of untrusted text
tests/              # the tests, with apply/ in its own folder
docs/               # the guide, the design, and the site's home page
.github/workflows/  # CI, the release to PyPI, and the documentation site
terraform/          # one EC2 instance for running Wonka unattended
```

The modules at the top of the package each own one concern:

| Module | Owns |
| --- | --- |
| `cli.py` | Argument parsing, the checks before any work, and turning known failures into CLI errors |
| `config.py` | Parsing and validating the config file |
| `settings.py` | Reading settings, resolving each role's model, and refusing retired variables |
| `models.py` | Providers, `ModelSettings`, and building chat models |
| `agent.py` | Running agents and reporting their progress |
| `tools.py` | The tools agents get, and which commands they may run |
| `environment.py` | Running every process that executes the clone's code |
| `workspace.py` | Issue folders, the lock, and `log.json` |
| `profiles.py` | The planned and merged profiles `log.json` records, and the rules that classify their files into modules and documentation |
| `targets.py` | Which repository an issue changes, and the branch names that lead back to the issue |
| `lessons.py` | Reading, appending, and compiling lessons |
| `guidelines.py` | Reading the repository's guidelines |
| `bot.py` | Wonka's name, reply marker, and `/wonka` command parsing |

## Configuration and models

### The config file

The config file, wherever the user guide places it, is never read from a
clone: a clone's code is untrusted, and the file decides which branches Wonka
force-pushes. A test keeps `config.example.toml` equal to the code's
defaults.

`config.py` parses the file into a frozen `Config` and checks every value, so
the rest of Wonka trusts the types. Every error names the file and the
problem. A `Config` holds:

- **Providers.** The built-in ones, merged with the file's tables.
- **Profiles.** Each `Profile` has a name, provider, model, effort, timeout,
  retries, and `efforts`.
- **Roles.** A role, or `default`, maps to its `Profile`.
- **Step limits.** `max_agent_steps` maps a role, or `default`, to its limit.
- **Typed sections.** `[github]` becomes `GitHubSettings`: the `GitHubHost`
  of `url`, the `org` and `repositories` that `work` takes, the
  `code_repositories` issues may change instead of their own, the label and
  status label prefix, branch prefix, draft mode, auto-merge policy, squash,
  skipped checks, trusted associations and logins, the bot run limit,
  `AppCredentials` or none, and the commit email domain, which may not be set
  with an App. `[apply]` becomes `ApplySettings` and `[paths]` becomes
  `Paths`; a relative path is relative to the file's folder.

`config.py` refuses retired sections, and `settings.py` the variables that
held settings before the file existed, each naming where its settings went.
`settings.py` reads the file for each accessor, such as `max_rounds()` or
`prefix()`.

### Resolving a role's model

A model reference, in `[roles]` or `WONKA_MODEL`, resolves in this order:

1. A profile from the file.
2. `<provider>:<model>`, when the part before the first `:` is a known
   provider. The rest is the model, so `ollama:qwen3:8b` sends `qwen3:8b`. It
   runs with the built-in tuning.
3. For `WONKA_MODEL` only, a provider guessed from the model's name.

`settings.model_settings` gives each role the profile of its line in
`[roles]`, else `WONKA_MODEL`, else `default` in `[roles]`, else the built-in
default. Every tuning setting comes from that one profile, so no
setting outlives a move to another profile. `Config.steps` gives the step
limit; `config.BUILTIN_STEPS` raises the review's, since it records a verdict
per criterion. `ModelSettings.profile` keeps the
profile's name for `wonka doctor`.

### Providers and requests

`models.py` defines a `Provider` (a name, an API, an optional `base_url`, and
the variable that holds its key) and the built-in providers. A provider
speaks one of three APIs:

| API | Name |
| --- | --- |
| OpenAI chat completions | `openai-chat` |
| OpenAI Responses | `openai-responses` |
| Anthropic Messages | `anthropic` |

Adding a provider is a table in the config file, not code.

`deepseek` speaks DeepSeek's Anthropic-compatible API. Once a request carries
tools, DeepSeek refuses every later request that does not send back the
model's reasoning; the Anthropic client sends it back as thinking blocks,
while the OpenAI client drops it. The provider caps an answer at 65,536
tokens, because the Anthropic client would otherwise cut an unknown model at
4,096 tokens, reasoning included. `mimo` caps one at 32,768, so a model that
loops is stopped long before the ~130K tokens MiMo's server allows.

**Output cap.** A profile's `max_output_tokens`, else its provider's, becomes
`ModelSettings.max_output_tokens`, sent as `max_tokens` to Anthropic and as
`max_output_tokens` on the Responses API; without one, the client's default
stands.

`ModelSettings` holds a provider, a model name, a reasoning effort (or none,
to leave the field out), a timeout, a step limit, and an output cap.
`ModelFactory.create` builds the LangChain chat model for one of them,
choosing the client by the provider's API.

**Reasoning effort.** Every provider takes the levels in `models.EFFORTS`.
Each model is sent its own name for the level: `Profile.effort` applies the
profile's `efforts` first, then `Provider.effort` renames the levels the
provider lacks to the nearest one it has. Moonshot and DeepSeek lack some
levels through their built-in `efforts`, and Anthropic through its API.

**Streaming.** Every model streams its answers, with usage, so the timeout
waits on each chunk instead of on an answer that reasons for minutes.
LangChain then calls the client's `_stream` and never its `_generate`. A model
that keeps streaming never trips that timeout; the agent's time limit stops
it. A read that times out after the answer began comes from the Anthropic
client as the network's own error, so Wonka raises it as `ModelTimeoutError`,
as before the answer began.

**Retries.** The SDKs' own retries are off, so every retry is Wonka's and is
logged. A busy refusal is a `ModelRateLimitError` or `ModelAPIError`, and a
429 counts as a spent quota when its type or code names one. Only a refusal
before the first chunk is retried, since a retry would repeat what was
already streamed.

### Before any work

`cli.py` loads `.env`, refuses retired variables, reads the config file, and
checks that the keys of the models a command uses, as the user guide lists
them, are set and not empty. All of this happens before anything is cloned or
any model is called.
`doctor` reports these problems as checklist lines instead.

## GitHub and git

`wonka.git` is the only package that runs `git` or `gh`. Commands call its
classes; agents have no access to it.

### Repository

`Repository` wraps one local clone. It opens or clones, fetches, pulls,
pushes, finds, creates, and switches branches, commits, discards uncommitted
changes, and lists the files git does not ignore or the next commit would
change. It also reads the pull request template and the guideline files,
skipping links. Clones are blobless (`--filter=blob:none`), so they are fast
but keep full history.

**The base branch**, which the user guide defines, is given to `Repository`
when it is built, so every operation relative to it,
from creating the issue's branch to the baseline tree, compares with the
remote base branch without callers naming one. `require_base` fails when the
fetched remote lacks it. `git ls-remote --symref ... HEAD` finds the default
branch without a clone.

**Updating the branch.** `update_onto_base` brings the branch up to date with
the base branch by one of the `UpdateMethod`s, `rebase` or `merge`. An update
that conflicts is aborted and returns `False`. `UpdateMethod` lives in the git
layer, and the config imports it.

Resolving conflicts uses these operations:

| Operation | Does |
| --- | --- |
| `start_update`, `continue_update` | Return the `Conflict` the update stopped on, or `None` once it is done. A `Conflict` names the commit a rebase replays or the base commit a merge brings in, a subject, and the conflicted files |
| `continue_update` | Stages every change, then commits a merge, or replays the rest of a rebase, dropping a commit the resolution left empty |
| `conflict_markers`, `commit_patch`, `branch_changes`, `base_changes` | Show the resolution what to look at |
| `abort_update` | Undoes a rebase or a merge |

An update that fails before it starts, or stops without conflicted files, is
reported with git's own message. Pulling the branch's own remote rebases with
`--rebase-merges`, so a merge commit not pushed yet is kept; a conflict there
is aborted and reported.

### GitHub API

`GitHub` wraps `gh api` for issues, pull requests, comments, review
threads, and check runs. Three choices are not obvious from the API:

- Draft changes and review threads go through GraphQL, since REST can neither
  change a draft nor show threads.
- A pull request is merged when `merged_at` is not null; otherwise its open or
  closed state stands.
- A failed GitHub Actions job's log is cut to the part before its last
  `##[error]` line, since the steps after a failure say nothing about it.

The branch is pushed to the repository the issue changes, its own unless
[the issue names another](#the-repository-an-issue-changes), and its pull
request is opened there. Forks are out of scope by decision: Wonka is for
repositories its user can push to.

### Hosts

`GitHubHost` (`git/host.py`) holds the normalized HTTPS web URL of
`[github]` `url`, github.com by default. A URL without `https`, with a port,
or with credentials fails loading the config file. Its API address is:

| Host | API |
| --- | --- |
| github.com | `https://api.github.com` |
| `<subdomain>.ghe.com` | `https://api.<subdomain>.ghe.com` |
| Any other | `<web-url>/api/v3` |

One command, installation, and workspace work with one host.
`IssueReference` and `RepositoryReference` accept only URLs on that host and
keep it when they build issue and clone URLs, including URLs in existing
logs. `.` and `..` are refused as owner or repository, since both become
folder names. Enterprise calls add `gh api --hostname`; github.com calls are
unchanged.

### Credentials

`GitHub` and `Repository` take the account Wonka acts as. Every `gh api` call
and network git command adds that account's variables for the repository to
its own environment. Network git commands use `gh auth git-credential` as the
credential helper for that process only, so no token is stored in the clone
or passed as an argument. Prompts are disabled, so a missing credential fails
fast.

### Whose comments count

`Trust.trusts` decides whose comments are read: an author whose association
is in `[github]` `trusted_associations`, or whose login, in any case, is in
`trusted_logins`. Associations stop at `OWNER`, `MEMBER`, and `COLLABORATOR`,
since anyone has a wider role on a public repository. The git layer reads no
settings: `settings.trust()` builds the value and callers pass it in.

Untrusted comments, comments carrying Wonka's reply marker whoever posted
them, and `/wonka` commands never reach a model. Only a `/wonka plan`
command's guidance does, fenced as a comment.

`Comment.bot` is true when GitHub types the author as `Bot`. GitHub App
logins end in `[bot]`, which a user login cannot, so a listed bot login
cannot be taken by a person.

## Identity

Wonka acts through an `Account` (`git/account.py`), which gives the variables
`gh` and git need for a repository, the identity of commits, and the name that
signs posts. `settings.github_account()` chooses one per command:

| | `UserAccount` | `GitHubApp` |
| --- | --- | --- |
| When | Neither App setting is set | `[github]` sets `app_id` and `app_key_file`; one alone is an error |
| Credentials | `GH_TOKEN`, `GH_ENTERPRISE_TOKEN`, or the `gh auth login` session | A short-lived installation token |
| GitHub shows | The token's owner, for pushes, pull requests, and comments | `<app-slug>[bot]` for everything |
| Commit identity | `wonka[bot] <wonka-bot@noreply.invalid>`, or `wonka-bot@<domain>` with `commit_email_domain` | `<app-slug>[bot]`, with `<id>+<app-slug>[bot]@users.noreply.<host>`, which links commits to the App's bot account |
| Posts signed | `— wonka[bot]` | `— <app-slug>[bot]` |

`noreply.invalid` belongs to no GitHub account. `commit_email_domain` serves
rulesets that restrict commit authors to the organization's domain. The
App's `<id>` comes from `GET /users/<app-slug>[bot]`.

The clone `apply` works in is opened with that identity. New commits are
authored and committed under it; commits a rebase replays keep their author
and are committed under it. The user's git configuration is neither read nor
changed: the identity reaches each git command through its environment.

### GitHub App tokens

`GitHubApp` signs a JWT with the private key (RS256, issued a minute in the
past for clock drift, valid for nine minutes after that). It makes its
requests through `urllib`, never through `gh`, so the JWT is never a command
argument:

1. `GET /app`, for the slug.
2. `GET /repos/{owner}/{repo}/installation`. For `work`'s organisation search
   it uses `GET /orgs/{owner}/installation`, then
   `GET /users/{owner}/installation`.
3. `POST /app/installations/{id}/access_tokens`, limited to the one
   repository, or to reading issues for the organisation search.

The token is kept per repository or owner and renewed when less than five
minutes remain, so a call longer than an hour keeps working. Threads share
one token. App requests use the host's API address, and the noreply email its
hostname.

The token reaches `gh` and git only as a variable of their own environment:
`GH_TOKEN` on github.com, or `GH_ENTERPRISE_TOKEN` with `GH_HOST` on
Enterprise. A user account adds nothing on github.com and only `GH_HOST` on
Enterprise. These variables override any user token or `gh` login. The token
never appears in Wonka's own environment, arguments, the progress log, `log.json`,
or an error.

Before anything is cloned, the command stops with a CLI error when:

- only one of the two settings is set;
- the key file cannot be read or holds no private key;
- GitHub rejects the ID and key: 404 for an unknown App, 401 for a wrong key;
- the App is not installed on the repository; the error links to
  `<web-url>/apps/<app-slug>/installations/new`.

## Workspace and state

### Folders

`workspace.py` maps each issue to its own folder, whose layout is in the user
guide, under the issue's own repository. Each issue has its own clone, so
issues that change one repository share only that repository's `lessons/`
and `baseline`, which sit beside its own issue folders.

`IssueWorkspace.all` finds only direct numeric issue folders, in sorted path
order. It skips `lessons/`, other names, and symbolic links, so no caller
follows a link out of the workspace.

### The lock

`plan`, `apply`, and `clean` keep a `run.lock` in the issue's folder, holding
their process id, while they work, so two commands never change one issue at
once. A lock whose process no longer runs is taken over. `work` and `serve`
hold the lock for an issue's whole action and call the unlocked forms, `plan_held` and
`apply_held`.

### The log

`log.json` is the issue's status and the state `apply` resumes from. It is
replaced atomically after every agent step and every phase change. A log with
another `version`, or JSON that is not an object, is rejected. Its full shape
is the `TypedDict`s in `workspace.py`: issue fields at the top, and a list of
`runs`, each with its `rounds` of implementation, `tests`, and `review`. The
fields below are the ones whose meaning the shape does not show.

**Issue fields:**

| Field | Meaning |
| --- | --- |
| `repository` | The `<owner>/<repository>` the issue changes, chosen when the log starts and never changed after |
| `status` | `new` (started by `work` before planning), `planned`, `rebasing`, `implementing`, `testing`, `reviewing`, `refactoring`, `publishing`, `failed`, `pr_open`, `merged`, or `closed` |
| `plan_sha256` | The plan the last run worked on, to detect an edited plan |
| `addressed_comments` | Comments already handled, with their edit time and whether each was `addressed` or `skipped` |
| `criteria` | The latest verdicts; with the last round's `tests`, what is still open |
| `ci_reviewed_commit` | The commit whose failed checks a run already worked on, so a failure that cannot be fixed does not start a run on every call |
| `draft_state` | The state Wonka last gave the pull request, `draft` or `ready`, or `manual` once a person changed it |
| `squashed` | True once the branch was considered for a squash, so it never is again |
| `merge_refused` | Set when GitHub refused the merge `auto_merge` asked for, so later calls leave the pull request to a person |
| `bot_runs` | Runs in a row started only by bots' comments |
| `bot_stop` | `stopped` once `bot_runs` reached `max_bot_runs`, then `announced` once `work` said so on the pull request; both clear when the count resets |
| `status_comment_id` | The comment `work` edits to show the issue's status |
| `status_labels` | The status labels Wonka put on the issue |
| `notice` | The last thing a notice asked a person to act on, so each is asked about once |
| `retry_after_run` | The number of runs when `/wonka apply` came, which has `work` resume work that stopped unfinished |
| `cancelled` | Set by `/wonka cancel`, cleared by `/wonka apply` and `/wonka plan` |
| `commands` | The `/wonka` comments acted on: kind, id, name, and `done` or `refused` |
| `fresh_branch` | Set by `/wonka plan` on work that had a branch, so the next `apply` drops what the clone holds and starts on a branch name no earlier work used |
| `superseded_pull_request` | The open pull request of the work a fresh plan replaced, until the new pull request closes it |
| `merged_lessons` | The lessons learned from unfinished work once its pull request merged, with their kind; present, even empty, once they were learned |
| `merged` | The merged pull request's profile: the files it changed and added, their modules, whether any is documentation, and the lines it added and deleted, read from the pull request's files on GitHub when `apply` or `clean` records the merge |
| `planning` | One entry per `plan` call, refused and failed calls included, with its model and token usage |

**Run fields:**

| Field | Meaning |
| --- | --- |
| `trigger` | `plan`, `resume`, `plan_updated`, `pr_comments`, `ci_failures`, or `conflicts` |
| `outcome` | `published`; `stalled` (published unfinished, after a round changed no file or a resumed run did not finish); `updated` (unfinished work brought up to date with the base branch, with no round); `failed` (rounds or conflict attempts ran out); `cancelled` (by `/wonka cancel`); `interrupted` (by Ctrl+C); or `error`, with an `error` message |
| `failure` | What a run that did not finish last failed on |
| `ci_failures` | The names of the failed checks the run was given |
| `rounds` | One entry per round; a round's `input` is the trigger, `test_failures`, `review_failures`, or `no_change` |
| `rebase` | One entry per attempt of the rebase agent: the commit, its subject, the conflicted files, the attempt number, the model, tool calls, usage, report, and whether no marker was left; absent when the update was clean |
| `refactor` | The fields of a round plus an `outcome`, `applied`, `reverted`, or `nothing`; absent when the refactor did not run, and `null` while it runs or after a call died in it |
| `lessons` | The lessons the run learned, with their kind; absent when it learned none |
| `model_calls` | The plain model calls: `triage`, `pull_request`, `commit`, `reply`, and `lessons` |
| `baseline` | The times of the baseline test run; absent when it was skipped |
| `tests` | The full suite's exit code, output tail, and times after the update of unfinished work; absent otherwise |
| `planned` | The profile of the plan the run applies: its SHA-256, its type and size from the plan's `## Category` line when it states legible ones, its step count, the files it names and those it creates, their modules, and whether any is documentation |

**Profiles.** The `planned` and `merged` profiles record file paths, not
only counts, and classify them with one module rule and one documentation
rule, so their values compare directly: a file's module is the folder
directly under the source root it lies in, recorded with a trailing slash,
and a file is documentation when it is a Markdown file or lies under a
`docs/` folder. The `planned` profile comes from the plan text alone, so the
same plan text always gives the same profile. A named file is a backticked
name ending in a familiar file kind, or one of the extensionless artifacts
such as `Makefile`, so code names, placeholders, and Wonka's own runtime
files stay out, and a bare name the plan also names by a full path is listed
once, by its path. A named file counts as created when its clause introduces
it as new: a create verb naming the file itself, `add` only when the words say
the file is new, or a `(new` marker after the name. The step count, like the
review's criteria, counts the items of the section's list at the indentation
of its first item; deeper lines, sub-bullets included, belong to the item
above them.

**Common fields.** `model` is the `<provider>:<model>` an entry used.
`tool_calls` summarise each call by tool and arguments, without file
contents; a review's `record_criterion` calls are one entry with their count
in `calls`, since its `criteria` hold the verdicts. `usage` is token usage by
model. `started_at` and `finished_at` are UTC times, recorded by runs,
planning entries, implementation agents, tests, reviews, refactors, rebase
attempts, and model calls. An entry whose work raised still records its
finish; one a call died in keeps its start and no finish.

**Compatibility.** Logs from before entries had times lack them and load
unchanged. A version-1 log whose `planning` is a single object is read as a
one-element list, and its version stays 1. The two profiles are optional at
version 1 as well: a log without them loads unchanged, and a merge recorded
before they existed never gains one. `plan` refreshes only the issue
details of an existing log and keeps its other fields and runs.

### The audit log

The log is also the agents' memory. Every implementation and review agent
receives the audit log: the rounds of all runs as JSON, with each run's rebase
attempts before its rounds and its refactor after them. It holds tool calls,
reports, test results, and review verdicts, but no token usage or times. Only
the latest review keeps every verdict; earlier ones keep only those they found
unmet. Past 30,000 characters the oldest rounds are dropped, and the latest
round is always kept.

## `plan`

Input: the URL of a GitHub issue.

1. Read the issue's title, description, and comments.
2. Take the issue's lock, open or clone the repository, and fetch. A base
   branch the remote lacks stops the command, naming the branch and the
   repository. A clone on the default or base
   branch is switched to the base branch and brought up to date. A clone on
   any other branch is left alone, because that branch holds work in
   progress.
3. Create or update `log.json` and append a planning entry. A new log starts
   with status `failed` and no runs; an existing log keeps its status.
4. Run the planning agent with the read-only tools (`list_files`,
   `read_file`, `search_files`). Its request carries the planning prompt, the
   issue, the repository's guidelines, and its lessons of both kinds. The
   agent explores the clone itself; no other repository text is sent up
   front. Its token usage is saved after every progress report, including
   when a model or step-limit error ends the call. Such a failure writes no
   plan, and a failed first call leaves the new log `failed`.
5. Save the agent's final message as `plan.md`, unchecked except that it must
   not be empty. The prompt asks for fixed sections: Summary, Steps, Tests,
   Acceptance criteria, Documentation, Risks and open questions, and
   Category, with optional For a person and `## Too large` sections after the
   acceptance criteria, and with at most eight acceptance criteria, since the
   review judges each. A too-large plan holds only the Too large section,
   listing the smaller issues to file, and no Category: it is never carried
   out, so it records no profile. The prompt names the limits Agent tools
   lists and puts a step under them in the For a person section, never in
   Steps or Acceptance criteria. Only after a plan is saved does a new log's
   status become `planned`.
6. Print the plan's path.

A plan whose first line is `## Refused` is the agent's refusal, which the
user guide describes. The plan is kept so a person can read the reason and
replace it, and `plan` prints the reason to stderr. A plan holding a
`## Too large` section is not carried out while it has one: `apply` exits 1
without touching the clone, and `work` shows the proposed split and waits for
a person.

## `apply`

Input: the `plan.md` in an issue's folder; the folder's `log.json` names the
issue. A plan that refuses its issue is an error before anything else. A plan
with a `## Too large` section exits 1 there too, printing the proposed split.

One call goes through these stages, stopping at the first that says there is
nothing more to do:

1. [Check the recorded pull request](#check-the-recorded-pull-request)
2. [Prepare the clone](#prepare-the-clone)
3. [Read comments and checks](#read-comments-and-checks)
4. [Choose the trigger](#choose-the-trigger)
5. [Run the baseline](#run-the-baseline)
6. [Resolve conflicts](#resolve-conflicts)
7. [Run the rounds](#run-the-rounds)
8. [Commit](#commit)
9. [Refactor](#refactor)
10. [Publish](#publish)
11. [Learn](#learn)

### Check the recorded pull request

Before touching the clone, `apply` checks the pull request recorded in the
log:

| Recorded | Then |
| --- | --- |
| None | Go on, without a lookup |
| Status `merged` | Print the merged status and URL, and exit 0 without a request |
| Otherwise | Read its state from GitHub |

A `merged` state is saved together with the pull request's merged profile,
read from its files on GitHub; a files read that fails is printed and records
nothing, so a later call records both. A `closed` state is saved as the log's
status. Either is printed with
its URL and recovery guidance, and ends the call with exit 0 before anything
else. A recorded `closed` is looked up on every call, so a reopened pull
request is found: an open state restores `pr_open`, and the work resumes on
the same pull request.

### Prepare the clone

1. **Open the clone.** Take the issue's lock and open or clone the
   repository. A rebase or merge an interrupted call left in the clone
   (`.git/rebase-merge`, `.git/rebase-apply`, or `.git/MERGE_HEAD`) is
   aborted before any other git command, which restores the branch and its
   work in progress. When the last run has a `refactor` entry without an
   outcome, the call died during its refactor: discard the uncommitted
   changes, mark the entry `reverted`, and restore the criteria verdicts of
   the run's last round.
2. **Choose the branch.** Use the one recorded in the log, else an existing
   local or remote branch starting with `<prefix><number>-`, else
   `<prefix><number>-<slug of the title>`. The prefix, `[github]`
   `branch_prefix`, keeps a branch someone else made for the issue from
   being adopted. An
   existing branch is checked out and pulled; a new one starts from the
   up-to-date base branch. A remote branch still at the log's `head_commit`
   is pulled only when the local branch is behind it: it holds nothing new,
   and the local branch may be that work rebased by a call that pushed
   nothing, which replaying onto the old commits would set in conflict with
   itself.
3. **Update the branch** with the base branch, as `[github]` `branch_update`
   says. An update that conflicts is aborted, leaving the branch as it was,
   and the run [resolves it](#resolve-conflicts).
4. **Install dependencies** with `uv sync --frozen` when the clone has a
   `uv.lock`, on every call, since the update may bring new dependencies.
   `--frozen` installs the lock file as committed and never rewrites it, so
   installing leaves no change that would look like work in progress.

### Read comments and checks

**Comments.** Look up the branch's open pull request and read its comments.
Keep those that are trusted, carry no reply marker, are not `/wonka`
commands, and are not in `addressed_comments` with the same edit time. While
`bot_stop` is set, bots' comments are left out too, so they stay new for
later. One `triage` model call then answers `act` or `skip` per comment.
Skipped comments ask for nothing; they are recorded in `addressed_comments`
at once. Only an explicit `skip` skips a comment.

**Checks.** Read the check runs of the pull request's head commit, unless it
is `ci_reviewed_commit`. The head counts whoever pushed it, since only those
who may write to the repository can. Keep the checks that concluded `failure`
or `timed_out`, with the logs of up to five GitHub Actions jobs, and note
those still running. Checks the token may not read are skipped, and so are
those matching a `[github]` `skip_checks` pattern (`fnmatch`, so `*` is a
wildcard).

### Choose the trigger

| Condition | Trigger |
| --- | --- |
| No previous run, or only `interrupted` ones | `plan` |
| `plan.md` differs from `plan_sha256` | `plan_updated` |
| Status is not `pr_open`, or the clone has uncommitted changes | `resume` |
| New or edited comments that ask for something | `pr_comments` |
| Failed checks on the pushed commit | `ci_failures` |
| The branch conflicts with the base branch | `conflicts`; after a `stalled` run, see [Resolve conflicts](#resolve-conflicts) |
| None of the above | No run: mark a green draft ready, and squash-merge it when the policy allows (see [Drafts](#drafts)), print the pull request URL, and exit 0, saying so when checks still run |

An `updated` run did not try the work again, and an `interrupted` one was
stopped by a person, so the checks that read the last run's outcome skip
them: `work`'s count of runs in a row that ended unfinished,
the status comment's last failure, and whether the last run stalled.

Wonka never waits for checks. Failed checks join the request of any run,
whatever its trigger, so comments and failures that arrive together are
handled in one run.

**The bot limit.** `apply/bots.py` stops a back and forth with review bots,
which review every push Wonka makes in answer to them. When a run starts:

| Run | `bot_runs` |
| --- | --- |
| `pr_comments` whose comments are all bots' | Adds one |
| Addresses a person's comment, or `plan_updated` | Resets to zero |
| Any other, such as `ci_failures` or `conflicts` | Unchanged |

Reaching `[github]` `max_bot_runs` records `bot_stop` and prints it, and
later calls print that bots are ignored.

### Run the baseline

When there is a trigger and the clone does not differ from the base branch,
run the full pytest suite before anything changes. A failure, a timeout, or a
missing pytest stops the command and starts no run, so rounds are never spent
on failures the work did not cause. Exit code 5, a suite with no tests yet,
passes.

A pass writes the base branch's tree, the hash of its files with the lock file
among them, to the repository's `baseline` file. A later call for any issue
that changes the repository, and whose base branch has the same tree, skips
the baseline. Every
full suite run, here and in the rounds, adds `-n auto` when the clone's test
environment has pytest-xdist.

### Resolve conflicts

When the branch conflicts with the base branch, `apply/rebase.py` resolves the
conflicts before the rounds. One module, one prompt, and the `rebase` role
serve both update methods; they differ only in the git operations and a few
lines of the request.

1. **Start the update again.** For each stop (every commit a rebase stops on,
   or the one stop of a merge), run the rebase agent with the repository
   tools. Its request carries:
   - what the update does, and which side of the markers is the branch and
     which the base branch, since a merge orders them the opposite way from a
     rebase;
   - the conflicted files;
   - the branch's side: the replayed commit's message and patch, or what the
     branch changed in those files since it left the base branch;
   - what the base branch changed in those files since then;
   - the plan, the guidelines, and the lessons of both kinds.

   Its prompt keeps what both sides meant, the base branch's behavior when
   they cannot both hold, and nothing outside the conflicts. The agent only
   edits files; Wonka runs every git command.
2. **Continue or retry.** When no conflicted file holds a marker, continue
   the update: a rebase replays its next commits, and a merge is committed.
   Otherwise give the same stop another attempt, naming the files that still
   hold markers, up to `max_rounds` attempts.
3. **Give up.** When a stop still holds markers after the last attempt, abort
   the update, which restores the branch, and fail the run as when the rounds
   run out, naming the commit, or `Merge <base> into <branch>`, and its
   files.
4. **Finish.** Run `uv sync --frozen` again and go on to the rounds, whose
   tests and review check the merged result. For the `conflicts` trigger,
   round 1 asks the implementer to fix what the merge broke and change
   nothing else.
5. **Update only unfinished work.** When the trigger is `conflicts` and the
   last run other than an `updated` one was `stalled`, run the full suite into
   the run's `tests` first. The rounds would only fail again on the criteria
   that run left unmet, so when the suite passes, the branch is pushed with no
   round, review, or refactor, and the run ends `updated`: `status`,
   `criteria`, and the draft stay as the stalled run left them, and the call
   exits 0. When the suite fails, the rounds run as above.

Each attempt is recorded in the run's `rebase` entries, and so in the audit
log.

### Run the rounds

Up to `[apply]` `max_rounds` rounds, each a new conversation; the audit
log and the clone carry the state within a call and across calls.

1. **Implement.** Run the implementation agent with the repository tools. Its
   request states why the round runs, and carries the plan, any review
   comments, the output of any failed checks, the files already changed, the
   guidelines and lessons of both kinds, and the audit log. Its final message
   is saved in the round and as `report.md`. An agent that reaches its step
   or time limit keeps its changes, and the round goes on. Its report is then written
   by the same model in one call without tools, from the plan and a text
   transcript of the round's conversation: what it changed, what it was doing,
   and what remains, after a line saying the round ended at its step or time limit.
   That call's tokens count in the round's usage. When it fails or answers
   nothing, the report says only that the round ended at its step or time limit
   before the agent wrote its report.
2. **Test.** Run the full pytest suite. A failure or timeout starts the next
   round without a review, since the round fails whatever the review finds.
3. **Review.** Run the review agent: a separate agent with its own prompt,
   conversation, and model, the read-only tools, and
   `record_criterion(criterion, met, evidence)`. It receives the plan, the
   diff against the base branch, the guidelines, the review lessons, and the
   audit log, which its prompt treats as a guide to where to look, not as
   evidence. The second review the user guide describes, after a review
   reaches its step or time limit, is a new conversation whose request first lists
   the criteria still without a verdict. The round keeps the verdicts of
   both, and their tool calls and token usage in one `review` entry. An unmet
   criterion starts the next round.
4. **Stall check.** A round that fails its tests or review without changing
   any file ends the rounds: the `git write-tree` hash of the working tree is
   the same before and after its agent, so more rounds would most likely fail
   the same way. When the branch differs from the base branch or has a pull
   request, the work is committed and published without a refactor, as the
   user guide describes. The outcome is `stalled`, `status` becomes
   `pr_open`, and no lessons are learned. Otherwise the run fails as when the
   rounds run out. A `resume` run that does not finish, the second in a row,
   is published the same way, so a person sees the work. Once a run, a round
   that changed no file gets one more round instead. When its agent reached
   its step or time limit, it was still reading, and its step-limit report hands the
   next round what it found. Otherwise the next round's input is `no_change`,
   which tells the agent it changed nothing, since an agent may answer with
   a plan or a description of the changes instead of making them.

**The review's criteria.** The review records one verdict on each of:

- every list item under the plan's `Acceptance criteria` heading, an indented
  line continuing its item;
- "The changes follow Wonka's security rules", always;
- "The changes follow the repository's guidelines", when it has guidelines,
  judged on code, tests, and documentation, not on commit or pull request
  rules;
- "The changes follow the repository's review lessons", when it has review
  lessons.

A verdict covers a criterion when its quote holds the criterion's words in
order, whatever their case, punctuation, or Markdown. A criterion no verdict
covers gets an unmet one. A review with no verdict at all, or whose second
review is cut short by its step or time limit too, gets an unmet verdict naming the
reason, so the round fails and the audit log says why. A pull request whose last run did not publish is never
marked ready.

**Cancellation.** `apply/cancel.py` snapshots the conversation comments of the
issue and its pull request, by revision, before triage and the baseline.
Checks before and after each round, between conflict attempts, and before
committing or pushing look for a new trusted `/wonka cancel` that is not in
`commands`. Comparing revisions avoids relying on local or GitHub clocks.

A cancel raises `CancelledError`, which conflict resolution passes on after
aborting its git update. The run records the outcome `cancelled` and restores
status `pr_open` or `planned`, so later command processing can still read the
pull request's conversation; `work` then acknowledges the command and records
the hold.

### Commit

Once the tests pass and every criterion is met:

- **Without a pull request,** one `pull_request` model call writes the title
  and a description that follows the repository's pull request template when
  it has one (in `.github/`, the root, or `docs/`). The title is the commit
  message, so it follows the guidelines' format, or Conventional Commits
  without guidelines. `(#<number>)` is added to a title that does not name
  the issue, and `Closes #<number>` to a description without it. A
  `## For a person` section the writer added is dropped.
- **With a pull request,** one `commit` model call writes the message, from
  what the commit is for (review comments, failed checks, conflicts, or an
  update of the work), the issue, the guidelines, the files it changes, and
  the implementer's report.

`commit.py` first drops a code block that wraps the model's whole answer. It
accepts a subject line only when it is not empty, has at most 100 characters,
does not open a code block, and, without guidelines, follows Conventional
Commits. Otherwise
it falls back to a fixed Conventional Commits subject for what the commit is
for, such as `fix: make CI pass (#<number>)`.

When there is nothing to commit and no pull request exists, the run fails:
the agent changed nothing.

### Refactor

The refactor runs unless the run addresses review comments, failed checks, or
conflicts. It gets one attempt and never fails the run: the committed work is
published either way.

1. Run the refactor agent with the repository tools. Its request carries the
   files the branch changed, its diff against the base branch (cut like the
   review's), the plan, the guidelines, the lessons of both kinds, and the
   audit log. Its prompt limits it to the code the diff adds or changes, has
   it read files only for context the diff leaves out, forbids changing
   behavior or what a test asserts, allows a design pattern only where it
   removes duplication or branching that exists, and accepts "nothing to
   change".
2. If it changed nothing, the outcome is `nothing`.
3. Otherwise run the full suite and the review. If both pass, commit with a
   `commit` message, falling back to
   `refactor: clean up the implementation (#<number>)`; the outcome is
   `applied`.
4. If the tests fail, a criterion is unmet, or the agent reached its step
   limit, discard the changes and restore the verdicts of the committed
   work; the outcome is `reverted`.

An error during the refactor leaves its changes for the next call to discard
when it [opens the clone](#prepare-the-clone).

### Publish

**Push.** A push that only adds commits is a plain one. When the update
rewrote history, the push is forced with
`--force-with-lease=<branch>:<commit>`, naming the remote commit last fetched,
so it is refused if anyone pushed since. Without a pull request, open one, as
a draft unless `draft` is `never`, and record its `draft_state`. A sentence
about the refactor is added to its description when one was applied, and
then the plan's `## For a person` section, last so no note falls under it. A
new pull request then closes `superseded_pull_request`, after a comment linking
to the new one; a close that fails is printed, and the next one tries again.

**Replies.** After addressing comments, `apply/replies.py` makes one `reply`
model call with the comments numbered. It answers each number with `changed`
or `declined` and a reply; a number it leaves out is declined with a plain
reply. After the push:

- each file comment (`review_comment`) gets its reply in its own thread,
  through the thread's first comment (`in_reply_to`), since GitHub takes
  replies only there;
- conversation comments and review summaries have no thread, so their replies
  join one conversation comment, not posted when every comment was on a file.

Every reply is signed and ends in the hidden marker, so it is never read back,
while someone else's later reply in the thread is.

**Resolving threads.** Unless `[github]` `resolve_threads` is `never`, read
the pull request's review threads, each with its comment ids and whether a bot
started it, and resolve the open threads of the comments answered `changed`
that the setting allows.

A reply, a thread read, or a resolution that fails is printed and the run goes
on. The comments are added to `addressed_comments` either way, so they are not
taken up again. After a run that was given failed checks, their commit is
recorded as `ci_reviewed_commit`; no reply is posted for them.

**Merging.** A later call with nothing else to do marks the green draft ready
and may squash-merge it under `[github]` `auto_merge`, as [Drafts](#drafts)
describes; it pushes and opens nothing.

### Learn

Once the run is recorded as `published` and its URL printed, the run learns
[lessons](#lessons). An error there ends the call like any other, but the run
stays published; only its lessons are lost.

### When a run does not finish

- When the rounds run out, status becomes `failed`.
- Any error marks the run's outcome `error` and is raised again.

## Drafts

`apply/draft.py` manages the draft state when `[github]` `draft` is
`until-green`; the user guide describes the behavior. How it decides:

- **Green** means every check on the head concluded `success`, `neutral`, or
  `skipped`, or there are none. It is never judged in the call that pushed,
  since CI may not have registered its checks yet. A token that cannot read
  checks never sees them pass.
- **The squash** folds the commits since the base branch, merges included,
  into one, force-pushed with a lease and recorded as `head_commit`. Its
  files are those whose checks passed, so it is marked ready without waiting
  for new checks. `squashed` keeps it to once. A branch of one commit, or one
  whose files in the clone differ from the head whose checks passed, is left
  as it is.
- **A person's change** is found by comparing the pull request's state with
  `draft_state` before changing anything; on a difference, `draft_state`
  becomes `manual`.
- **The merge** happens on a call that finds the ready pull request green,
  after the draft step. `merge` requires a plan whose `## Category` size is
  `S` or `M` and not larger than `[github]` `auto_merge`, and a measured
  profile from the pull request's files that fits `SIZE_LIMITS` for that size,
  so changed lines, files, and modules each stay within it. It also requires
  no `## For a person` section, a draft state Wonka still manages, no
  reviewer whose latest decision is `CHANGES_REQUESTED`, and
  `Repository.has_foreign_commit` false for the head whose checks passed, so
  every commit on it since the merge base is Wonka's; a head the clone has
  not fetched counts as foreign. It sends a squash merge titled like the pull
  request and pinned to that head with `sha`, so GitHub refuses it once the
  branch moved, and records the merged profile in the log with status
  `merged`. A refusal is recorded as `merge_refused` and leaves the
  pull request open, and no later call retries it.

## Lessons

### Files

`lessons.py` reads and appends the files in a repository's `lessons/`
folder, one per kind:

| File | Read by |
| --- | --- |
| `implement.md` | The agents that plan, write, and refactor code |
| `review.md` | The review agent |

Each lesson reaches an agent inside a `<lessons kind="…">` fence.

### Learning

`apply/learn.py` runs after a run publishes. It looks at that run and the
unpublished runs right before it, because a run whose rounds ran out shows
what blocked it but not what fixed it:

| Evidence | Kind | The request also carries |
| --- | --- | --- |
| A round whose tests or review failed, or failed CI checks | `implement` | The failed checks' output |
| People's review comments the run addressed; bots' teach nothing | `review` | Those comments |

For each kind with evidence, one `lessons` model call gets the `lessons.md`
prompt, the existing lessons of that kind, the guidelines, and the audit log
of those runs. The prompt asks for no more new lines than Wonka keeps; for `covered:`
followed by the existing lesson or guideline when one already says what a
candidate would; and for no lesson that contradicts the guidelines.

Wonka keeps only `- Always` and `- Never` lines of at most 200 characters
whose words differ from every existing lesson, up to the user guide's limit
per run, and adds `(#<issue>)` to each. They are appended in one write, so two `apply` calls on
one repository cannot lose each other's lessons, and people's edits are kept.
The count and file are logged at INFO, each lesson at DEBUG, and every lesson
is recorded in the run's `lessons`. A run without evidence makes no call.

**Merged unfinished work.** Work whose last run, other than an `updated` one,
did not publish teaches nothing at publish time. `learn_merged` learns from it
once a person merged its pull request: `apply` calls it when it finds the pull
request merged, and `clean` before it deletes the clone. It takes every run
since the last published one, and only `implement` lessons, by the same
evidence, limits, file, compilation, and prompt; the request adds that a person
finished the work, which the audit log does not show. The lessons go to the
log's `merged_lessons`, which is written even when none was learned, so the
pull request is learned from once. A failed call writes nothing and is printed,
and the command goes on.

### Compiling

Before learning, a full file is compiled, as the user guide describes:
`Lessons.compilation` picks the lessons, one `compile_lessons.md` model call
rewrites them with the lessons that stay and the guidelines as context, and
`Lessons.compile` accepts the answer only when the file has not changed since
the lessons were picked. It archives the replaced lessons first, then writes
the file through a temporary file and a rename, with the compiled lessons
where the oldest replaced one was and every other line unchanged. A file
still full afterwards gets no learning call, and a message asks the user to
prune it.

## `work`

### Choosing repositories

`work` chooses its repositories as the user guide describes. The config
parser has already refused a `repositories` entry that is not
`<owner>/<repository>`.

- **Listed repositories** are each read with their own request, in the order
  given. A failed listing is printed and counted as a failure, and the others
  go on.
- **An organisation** is read with one paginated `search/issues` request for
  `org:<org> label:"<label>" is:issue is:open`, which matches a user account
  too. Wonka reads every page's `items` and leaves out pull requests. The
  search returns at most 1,000 results, so later issues wait for a later
  call, and it lags a newly added label by a few minutes. Its issues are
  grouped by repository, taken by name.

Each repository keeps its own workspace folders. Its open issues
with the `[github]` `label` are taken in turn; pull requests, which GitHub
lists as issues too, are left out. The label is the only filter, so
only people who can label issues decide what Wonka works on. Every agent
reads the lessons afresh, so a lesson learned on one
issue applies to the next.

### The repository an issue changes

`targets.code_repository` chooses it from the issue's labels and `[github]`
`code_repositories`, as the user guide describes, when the issue's log starts:
in `work`'s first action on it, or in a `plan` call without a log. The log's
`repository` keeps it, so later label changes cannot move work a clone,
branch, or pull request already holds. An issue it cannot choose for raises
before any log is written, and is retried at the next call.

Everything about the code goes through `repository`: the clone and its
credentials, the branch, the pull request, its comments and checks, the
lessons, and the baseline. The issue, its status comment, notices, and
`/wonka` commands stay on the issue's own repository. Each `Command` records
the repository of the issue or pull request it was written on, so its reply
goes back there. The pull request, its commit messages, and its lessons name
the issue as `IssueLog.mention`: `#<number>` in its own repository,
`<owner>/<repository>#<number>` in another, so `Closes` reaches across.

A branch in another repository than its issue's is named
`<prefix><owner>/<repository>/<number>-...`, after the issue's repository, so
it never collides with that repository's own `<prefix><number>-...`
branches. `targets.branch_issue` reads both forms back.

### Skipping an issue

An issue is skipped, without counting a failure, when:

- **It is blocked.** The listing's dependency summary gives each issue's
  blocker count. Only for a nonzero count are its blocking issues read; open
  ones are printed, as a number in the same repository or a URL in another.
- **The pull request limit is reached.** The open pull requests of the
  repository the issue changes are listed once per call, and those on a
  branch `targets.branch_issue` reads mark their issue as in review. An issue
  whose action leaves an open pull request joins them. Without a log yet, an
  issue's repository is read from its labels, which costs one more request
  only when `code_repositories` is set.

### One issue's action

Holding the issue's lock throughout, `work`:

1. Starts the issue's log, with status `new`, the first time it takes it.
2. [Carries out its new commands](#commands).
3. Decides the next action, the first that applies:

   | Situation | Action |
   | --- | --- |
   | `cancelled` is set | Skip, and say so |
   | No `plan.md` | Run `plan` |
   | The plan refuses the issue | Skip and print the reason, until `/wonka plan` |
   | The plan has a `## Too large` section | Skip, showing the proposed split and waiting for a person to split the issue or `/wonka plan` it as one pull request |
   | `plan_sha256` is the plan's hash, no `/wonka apply` came since the last run, and the last run is `stalled` or the last two did not finish | With a pull request, run `apply` waiting: only a person's new comment on the pull request starts a run, as `pr_comments`, and bots, CI failures, and conflicts are left alone. Without one, skip and say so, until `/wonka apply` or `/wonka plan` |
   | Otherwise | Run `apply`, which decides whether there is anything to do; after one run that did not finish, it is a `resume` |

   A `/wonka plan` after unfinished work hands the planner the plan and its
   last run's `failure`, so the new plan avoids what stopped it. When the
   work had a branch, the command also clears the log's branch, pull
   request, and the state that went with them, records an open pull request
   as `superseded_pull_request`, and sets `fresh_branch`.

   When the `apply` run ends `cancelled`, the new commands are carried out
   again, so the cancel that ended it holds the issue at once.
4. [Shows the outcome](#status-comment) in the issue's status comment.
5. When the log has `bot_stop` `stopped`, comments once on the pull request
   with the reason and how bots are answered again, and records `announced`.
   The issue keeps its label.

`work` prints `Issue <url>` before each issue, then what `plan` and `apply`
print for it. It keeps no state of its own: what each issue needs comes from
its folder.

### Commands

`work/commands.py` reads the conversation comments of the issue, and of its
open pull request, that are not yet in `commands`, and runs the commands the
user guide lists in the order they were written. A comment carrying the reply
marker is never a command. What each records:

| Command | Log |
| --- | --- |
| `apply` | Clears `cancelled` and sets `retry_after_run`, so the next step retries the plan; refused, with a reply, when the plan refuses the issue or is too large for one pull request |
| `plan [guidance]` | Plans again at once, with the guidance fenced as a comment at the end of the planning request; clears `retry_after_run` and `cancelled`, and starts work that had a branch afresh, as above |
| `cancel` | Sets `cancelled` |

Every command, and a `/wonka` line in a file comment or review summary, is
recorded in `commands` as `done` or `refused`.

### Status comment

`work/status.py` posts one status comment per issue, marked
`<!-- wonka:status -->` and recorded as `status_comment_id`, and edits it in
place afterwards. A plan too large for one pull request shows the proposed
split in the comment and in its notice. A recorded comment GitHub answers 404
for, because a person deleted it, is replaced by a new one. Once the work has a pull request, a
notice goes on it rather than on the issue, and one about a failure ends
with what failed. A notice is posted only when `notice`
shows the same was not asked before. A failure to post or edit is printed
and `work` goes on.

The same call sets the issue's status labels: `planned` for a plan that does
not refuse the issue, `size-` and the size its `## Category` gives, when it
gives a legible one, and the one its situation maps to, if any.
`status_labels` records the labels Wonka put on, so only a change costs
requests, and the issue's labels are never read. A label that cannot be put
on is printed and left out of `status_labels`, so the next call tries again.

### Failures and exit code

A failure that concerns one issue is printed to stderr, and the next issue is
taken: a `git` or `gh` error (reading blockers included), a held lock, a
failing baseline, a step or time limit, or a model timeout. Other model errors, such
as a rejected key or a rate limit, would fail every issue, so they stop the
command with the usual CLI error. `work` exits 1 when any issue failed, and 0
otherwise.

## `serve`

`serve/command.py` runs a standard-library `ThreadingHTTPServer` on `[serve]`
`address`, with a `StepQueue` and `[serve]` `workers` worker threads. It needs
`WONKA_WEBHOOK_SECRET`, and exits 1 before listening without it.

### Receiving a delivery

`Receiver.deliver` answers `POST /webhook`:

| Delivery | Answer |
| --- | --- |
| Missing or wrong `X-Hub-Signature-256` | 401; nothing else is read |
| A body that is not GitHub's JSON | 400 |
| A GitHub error while routing | 502 |
| No issue concerned | 204 |
| One or more issues concerned | 202, at once |

`serve/events.py` checks the signature as the body's HMAC-SHA256 under the
secret, compared in constant time. One line on stderr names each delivery's
event and, per issue, whether it was queued, already waiting, or
cancelled.

### Routing

`Router.route` reads only the event's name and, from the payload, the
repository's `full_name` and default branch, the action, the label's name,
issue and pull request numbers, issue labels, a comment's id, head branches,
and commits:

| Event | Issues |
| --- | --- |
| `issues` `labeled` | The issue, when the label is `[github]` `label` |
| `issue_comment` `created` or `edited` on an issue | The issue, when it carries the label |
| `issue_comment` on a pull request | The issue its head branch names, read from GitHub |
| `pull_request_review`, `pull_request_review_comment`, unless `deleted` | The issue the head branch names |
| `check_suite` `completed` | The issue of a pull request whose head is that commit |
| `push` to the base branch | The labelled issues with an open pull request, from GitHub |

A branch names an issue when it is `<branch_prefix><number>-...`, an issue of
the same repository, or `<branch_prefix><owner>/<repository>/<number>-...`,
an issue of another one whose log says it changes this repository. A
`/wonka cancel` is read back from the repository the delivery came from,
which for a pull request is the repository the issue changes.

### The queue

`StepQueue` holds each issue once, so an issue added while its action runs
gets exactly one more. Each worker takes the first waiting issue that is not
running and runs `work.command.step`: one issue of `work`, with its blockers
always looked up. Its failures are printed as `work` prints them, and any
other exception is printed too, so the server goes on.

**Shared files.** Issues that change one repository share its `lessons/`
folder and `baseline` file. Each read-then-write of a lessons file holds a lock of the
process, so concurrent actions never lose each other's lessons; the
`baseline` is one short write, and an action that reads it half-written only
runs the tests again. `[github]` `max_open_pull_requests` is checked when an
action starts, so actions on one repository that start together may each open
a pull request.

**Cancels.** For a comment delivery not yet handled, the router reads the
comment from GitHub and checks that it is a trusted conversation
`/wonka cancel`. `StepQueue.cancel` then takes the issue out of the queue and
schedules a commands-only task, which the workers take before ordinary
actions: it acknowledges the hold and updates the status comment without
starting `apply`. A running action finds the cancel itself; the commands task
waits in the queue until that action ends. A replayed delivery of a handled cancel removes nothing.

## `status` and `clean`

Both read the issue folders `IssueWorkspace.all` finds.

**`status`** prints a row per folder, its age from the log's `updated_at` and
its tokens summed over every usage entry in the log. Cache reads and writes
are taken out of `input_tokens`, which LangChain reports with them included.
It never builds a GitHub client or a model. A missing or
unusable log is named on its folder's line and does not stop the others.

**`clean`** deletes the clones of finished issues:

1. Folders without a readable log holding a pull request number are kept.
2. For the rest, it takes `run.lock` before the lookup and holds it through
   deletion. A live lock is reported and the folder kept; a stale one is
   taken over.
3. It reads the recorded pull request's state through `GitHub`, building the
   client only for the first lookup. A log already `merged` or `closed` is not
   looked up again, and without `--purge` its folder is skipped once its clone
   is gone.
4. Only `merged` and `closed` delete, as the user guide describes. A merged
   pull request of unfinished work is first learned from (see Learning),
   which updates `updated_at`. The state is written to the log's `status`,
   keeping its `updated_at` so `status` shows when work last happened, and a
   merged state is written together with the pull request's merged profile,
   read from its files on GitHub rather than the clone. Then the folder's
   contents are deleted. Lookup failures never delete; a files read that
   fails is printed and keeps the clone for the next call.

Each deleted path is printed, and `Nothing to delete.` when there are none.
`clean` never looks at the issue's state.

## `setup`

`setup/command.py` is the guided first run, and `setup/prompts.py` asks its
questions: `Menus`, built on `questionary`, on a terminal, and `Lines`, plain
`input()` prompts, when standard input or output is piped. It edits the
config file `settings.config_path()` names and `~/.wonka/.env`, each started
from its packaged example, which ships inside the wheel and is read with
`importlib.resources`. Each change replaces one line in place, keeping every
other line and comment, and the result is validated with `load_config` before
the file is replaced. Keys never reach standard output.

`gh auth login` runs attached to the terminal, because it prompts. Setup ends
with `doctor.local_checks` and, on request, `doctor.model_probes`.

`cli.py` loads `~/.wonka/.env` through `settings.load_home_env()`, which sets
only variables still unset or empty. Setup calls it again after writing a
key, so its checks and the command it was offered from see the key.
`setup.command.needs_setup()` decides when a command offers setup.

## `doctor`

`doctor/command.py` runs independent checks, collecting failures rather
than stopping at the first. Unlike other commands, it skips the key checks
before work and reports config and retired-setting errors as lines. A retired
variable gets a line only when it is set, roles that resolve the same share
one line, and a closing line counts the results. The redaction covers known
GitHub and provider credentials, in every line and debug message.

| Checks | What they do |
| --- | --- |
| Local, always | Tools, `.env`, the config file, the GitHub identity, the workspace, prompt overrides, retired variables, and each role's model |
| Models, with `--models` | One minimal request per distinct provider and model, through `ModelFactory`, with one no-op tool offered but not forced, since Wonka's agents never force a tool and Moonshot refuses a forced tool while thinking. Only an answer that calls the tool passes. Missing keys, rejected credentials, unknown models, timeouts, and missing tool calls are separate failures. Without the flag, no model client is built |
| Repository, with a URL | Reads the issue and comments, lists pull requests and check runs, finds the default branch with `ls-remote`, checks that `[github]` `base_branch` exists, and reads the base branch's check runs and its `uv.lock`, base64-decoded, through the contents API |

An App installation failure gives the installation link and leaves the
checks that depend on it not verified.

## Agents and tools

### Running an agent

`agent.py` builds every agent and reports its tool calls and token usage after
each step, including when it ends with an error.

A run has two limits. The role's `max_agent_steps` is passed unchanged as
LangGraph's `recursion_limit`, which counts steps as the user guide defines
them. The agent must finish before the limit, so
one tool round and a final answer, three steps, need a limit of four. An agent
that reaches it raises `StepLimitError`, which holds the conversation so far;
`transcript` renders it as text for a call without tools, with tool calls
reduced as in the log, each tool result cut to 500 characters, and the oldest
turns dropped first. Each agent's system prompt ends with
its limit and the tool-calling turns it leaves, so the agent can keep its last
turns for its checks and its report.

The other is `[apply]` `agent_timeout_seconds`, set for the agent's model calls
through a context variable in `models.py`. A LangChain callback checks it when
each call starts and at each streamed chunk, and the HTTP client of every
model `ModelFactory` builds checks it between any two reads of an answer. So
it stops a model that keeps answering, which the profile's timeout never
does, and a server that keeps the connection alive with events the clients
drop, such as Anthropic's pings, which no callback sees. It raises
`TimeLimitError`, a `StepLimitError` holding the conversation, so every caller
treats running out of time as running out of steps. A tool call is not
interrupted; `command_timeout_seconds` bounds the commands.

An answer that ended at the model's output limit (`status` `incomplete` on the
Responses API, `finish_reason` `length` on chat completions, `stop_reason`
`max_tokens` on Anthropic) raises `CutOffError` as soon as it arrives, before
the tools run any call in it. Such an answer is what a model that loops
leaves, and a tool call cut short comes back from MiMo as plain text, which
would otherwise read as the agent's final answer. `CutOffError` is a
`ValueError`, so it fails only the issue's call. Calls without tools keep
their fallbacks instead.

### Roles

Each agent and plain model call belongs to a role, which gives its model and
settings and names its prompt file:

| Agent or call | Role | Tools |
| --- | --- | --- |
| Planning agent | `plan` | Read-only |
| Implementation agent | `implement` | Read-only and editing, plus `run_command` |
| Report of a round at its step or time limit | `implement` | None; one model call |
| Review agent, also after a refactor, and once more at its step or time limit | `review` | Read-only, plus `record_criterion` |
| Refactor agent | `refactor` | Read-only and editing, plus `run_command` |
| Rebase agent | `rebase` | Read-only and editing, plus `run_command` |
| Comment triage | `triage` | None; one model call |
| Pull request text | `pull_request` | None; one model call |
| Commit message | `commit` | None; one model call per commit after the first |
| Reply | `reply` | None; one model call |
| Lessons | `lessons` | None; one model call per kind |

### Tools

All tools live in `tools.py`:

| Tool | Kind | Does |
| --- | --- | --- |
| `list_files(path)` | Read-only | Lists the files below a path that git tracks or would track, so ignored files never appear |
| `read_file(path, start_line, end_line)` | Read-only | Returns a text file, or the lines from `start_line` to `end_line` |
| `search_files(pattern, path)` | Read-only | Returns the lines below a path that match a regular expression, as `path:line: text` |
| `write_file(path, content)` | Editing | Creates a file or replaces all of it |
| `edit_file(path, old_text, new_text)` | Editing | Replaces one piece of text that occurs exactly once |
| `move_file(source, destination)` | Editing | Moves or renames a file, never overwriting one |
| `delete_file(path)` | Editing | Deletes a file |
| `run_command(command)` | Command | Runs pytest, Ruff, or a command the guidelines name |

What one call returns is limited, so a large file, a long listing, or a
verbose test run cannot fill an agent's context, and every cut is stated in
the result:

| Tool | Limit |
| --- | --- |
| `read_file` | 20,000 characters, cut at a line end, naming the `start_line` to continue from |
| `run_command` | The last 20,000 characters of each output stream, where failures are reported |
| `list_files` | 500 files |
| `search_files` | 100 matches of at most 200 characters each |

A call that is refused or fails returns a message starting with `Error:`
instead of raising, so one wrong path does not end the run.

## Security boundaries

Wonka merges a pull request without a person only when `[github]` `auto_merge`
allows it and the work is small, green, and only Wonka's own: the plan's size
fits the policy and the measured change, nothing is left in a `## For a
person` section, no review requests changes, and every commit on the branch
is Wonka's.

### Prompts and untrusted text

Prompts are packaged files in `prompts/`, read only through
`prompts.load(name)`, which returns `security.md` followed by the named
prompt. The named prompt comes from the user's prompts folder (`[paths]`
`prompts`) when it has one of that name, and never from a cloned repository.
`security.md` is always the packaged file, so no override can weaken the
security rules.

Every piece of text Wonka did not write reaches a model through
`prompts.fence(tag, text, **attributes)`. It wraps the text in one of a fixed
set of tags (`issue_title`, `issue_body`, `comment`, `plan`, `report`,
`audit_log`, `ci_check`, `diff`, `changed_files`, `template`, `lessons`,
`guidelines`, `transcript`) and escapes the `<` of any of those tags inside it, so the text
can neither close its fence nor forge another one, such as a maintainer's
comment. Other angle brackets are kept, so code reads as written, and
attribute values are escaped.

Untrusted text includes issue text, review comments, CI output, plans,
reports, the audit log, lessons, and repository files. Two kinds need more:

- **Guidelines** are the repository's own files. They are read only from
  the fixed paths the user guide lists, never through a link, cut at the
  guide's limit, and fenced. The
  prompts let them steer how code, tests, documentation, and commit messages
  are written, and nothing else.
- **Lessons** outlive their issue and reach every later issue of the
  repository. They are learned only from trusted people's comments and
  Wonka's own log. The `lessons.md` prompt refuses lessons about credentials,
  the environment, the network, CI workflows, Wonka's tools, or its security
  rules. The files live outside the clone, so no agent can write them, and
  Wonka names the file each new lesson went to, where a person reads and may
  delete it.

`security.md`, before every prompt, takes precedence over all of that text.
The code an agent plans, writes, or runs must not read, list, print, store, or
send credentials or the environment as a whole; must not read or write outside
the repository, except a test's own temporary folders; and must not delete in
bulk or weaken tests and CI. Tests must not reach the network or read
variables they did not set. A plan step does not lift a rule: the planner
leaves such steps out or refuses the issue, the implementer skips them and
says so, and the reviewer's security verdict fails the round. Reports, pull
request text, and replies never quote environment values, secrets, or raw
output. These rules steer the models; the tools do not enforce them.

### Agent tools

- No agent has network, git, deployment, package-installation, or arbitrary
  filesystem tools.
- File paths must resolve within the clone. Path traversal, links that lead
  outside it, and excluded files are refused: `.env` files, `.git`, `.venv`,
  tool caches, and `node_modules`. The templates `.env.example`,
  `.env.sample`, and `.env.template` hold names, not values, so agents may
  read and change them.
- The editing tools refuse paths under `.github/workflows`.
- When `write_file` or `edit_file` leaves a `.py` file Wonka's Python cannot
  parse, the file is kept and the result names the line and the error, so the
  agent fixes it in its next turn. The file is parsed with `ast`, never run.
- `run_command` runs pytest and Ruff. `pytest`, `ruff`, and the same with a
  `uv run` or `python -m` prefix run as `<python> -m <module>`, with the
  clone's `.venv/bin/python` when it exists and the running interpreter
  otherwise. `uv` itself is never run by a tool. A timeout is reported to the
  agent as text.
- `run_command` never starts a shell. It carries out the shell syntax agents
  write most itself: commands joined by `&&` run in order until one fails, a
  final `| tail -N` or `| head -N` keeps that many lines of each output, and
  `2>&1` is dropped, since both streams are returned. Each joined command must
  be permitted on its own, and all are checked before the first runs; any
  other shell syntax is refused with a message naming what is accepted.
- Ruff is limited to `ruff check` and `ruff format`, with `--fix`, `--diff`,
  `--statistics`, and `--check`, and paths inside the clone. Other options are
  refused, since several read or write a path of the caller's choosing. Ruff
  does not run the code it checks.
- `run_command` also runs a command the guidelines write as code, in a code
  span or a line of a fenced block, matched after dropping a trailing
  `# comment` and collapsing whitespace. The list is read when the tools are
  built, so an agent cannot permit a command by editing the guidelines in the
  same round. `git` and `gh` are refused. The command runs as written, in the
  clone, with the clone's `.venv/bin` first on `PATH` and `UV_FROZEN=1`, so
  `uv` never rewrites the lock file.

### Code under test

The tool limits bound the agents, not the repository's code. pytest,
`uv sync`, and the guidelines' commands run the clone's code with the user's
permissions, network and filesystem included. Every such process starts in
`environment.py`; `tools.py` decides which commands an agent may ask for, and
`environment.py` runs them, so a sandbox would replace only the latter.

`environment.py` builds their environment:

- It drops every variable whose name ends in `_TOKEN`, `_KEY`, `_KEY_ID`,
  `_SECRET`, or `_PASSWORD`, so the GitHub token, provider keys, and cloud keys
  such as `AWS_SECRET_ACCESS_KEY` are not inherited. That includes
  `GH_ENTERPRISE_TOKEN`, `GITHUB_ENTERPRISE_TOKEN`, and
  `WONKA_WEBHOOK_SECRET`.
- It drops `SSH_AUTH_SOCK`, so that code cannot sign in with an SSH agent
  forwarded by `ssh -A`.

A GitHub App's installation tokens never enter Wonka's own environment, so
they need no dropping. Credentials stored in files are not protected.

### Webhooks

- `wonka serve` acts only on deliveries signed with `WONKA_WEBHOOK_SECRET`.
  The signature is checked before the body is parsed.
- A signed payload is still untrusted. It only chooses which issues get an
  action, and which comment to read back from GitHub to recognise a
  `/wonka cancel`. A branch named after another repository's issue chooses
  it only when that issue's local log already records the branch's
  repository, so a branch anyone with push access creates cannot lead Wonka
  to an issue it never took. The action reads the issue, its comments, and its pull
  request from GitHub, so a delivery cannot put text in front of a model.
- `serve` speaks plain HTTP on a loopback address by default; TLS and a public
  URL belong to a proxy or tunnel in front of it.

### Releases

`.github/workflows/publish.yml`, the release CONTRIBUTING describes, keeps
these boundaries:

- One `build` job builds the sdist and wheel with `uv build --no-sources`.
  The publish jobs only download that artifact and upload it with
  `pypa/gh-action-pypi-publish`, which attaches PEP 740 attestations, so PyPI
  gets exactly the files TestPyPI got.
- The workflow's default permission is `contents: read`. Only the two publish
  jobs get `id-token: write`, for Trusted Publishing, and they run no code
  from the repository.
- Each checkout sets `persist-credentials: false`, so no token stays in the
  build's git config.

The `package` job of `ci.yml` builds the same way on every pull request,
checks the metadata with `twine check --strict`, and runs `wonka --version`
and `wonka --help` from the wheel alone, so a file missing from it, such as a
prompt, fails before a release. `wonka --version` reads the installed
package's metadata.

## Error handling

Errors go to stderr. The progress log and the result, a plan path or pull request
URL, go to stdout, the result last. Unexpected errors propagate without
custom recovery.

`cli.py` turns the known failures into CLI errors: config and retired-setting
errors, missing keys, model errors (each with what to do, such as checking
billing for a spent quota, or the provider's message otherwise), a failing
baseline, `git` and `gh` failures, and a planning agent's step or time limit. In
`apply`, either limit ends the round, not the command, and in `work` one
issue's failure does not stop the others (see
[`work`](#failures-and-exit-code)).

## Logging

Every command attaches a stdout handler to the `wonka` logger only, so
libraries stay quiet. Each module logs through its own
`logging.getLogger(__name__)`. INFO shows what is being worked on, and
`--debug` adds DEBUG, the full log.

Status changes and the start of runs and rounds are logged at INFO from
`workspace.py`, so the progress log follows `log.json`. Every `git` and `gh`
command is logged at DEBUG from `git/process.py`, and tool calls without file
content.

## Testing

The tests use pytest and need no network, GitHub token, API key, or paid
request:

- LangChain models and agents are mocked. The agent runner is also exercised
  with a real LangChain agent driven by a scripted model.
- Git operations run against temporary local remotes.
- `gh` is replaced by canned responses. An autouse fixture in `conftest.py`
  fails any test that would run the real `gh`, which would use the
  developer's login.
- Config tests use files in a temporary folder. The test environment points
  `WONKA_CONFIG` at one that sets only `[paths]` inside the test's folder, and
  runs from a folder without `.env`. `helpers.configure` adds tables to it.

# Wonka: Design

This document explains how Wonka is built: its components, the steps each
command takes, the state it keeps, and the limits placed on its agents. It is
written for contributors. What Wonka does for its users, and how to install,
configure, and run it, is in the
[README](https://github.com/moises-querol/wonka#readme) and the
[user guide](GUIDE.md).

## Overview

Wonka turns a GitHub issue into a reviewed pull request. Two commands do the
work on one issue, and two more drive them for many:

| Command | Role |
| --- | --- |
| `plan` | Reads the issue and the code, and writes `plan.md` |
| `apply` | Implements the plan, opens the pull request, and follows up on it |
| `work` | Takes the next step of every labelled issue, once |
| `serve` | Takes the next step of the issues a GitHub webhook delivery concerns |

`status`, `clean`, `setup`, and `doctor` inspect, tidy, configure, and check
an installation.

```text
          GitHub (issues, pull requests, checks, comments)
               ▲                              │
     git, gh   │                              │ webhooks
               │                              ▼
  ┌────────────┴───────────┐        ┌───────────────────┐
  │ wonka.git              │        │ serve             │
  │ Repository, GitHub     │        │ queue, one worker │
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
| `lessons.py` | Reading, appending, and compiling lessons |
| `guidelines.py` | Reading the repository's guidelines |
| `bot.py` | Wonka's name, reply marker, and `/wonka` command parsing |

## Configuration and models

### The config file

Settings live in one TOML file, `WONKA_CONFIG` or `~/.wonka/config.toml`. It
is never read from a clone: a clone's code is untrusted, and the file decides
which branches Wonka force-pushes. The environment holds only secrets,
`WONKA_CONFIG`, and the `WONKA_MODEL` override. `config.example.toml` states
every default, and a test keeps it equal to the code's.

`config.py` parses the file into a frozen `Config` and checks every value, so
the rest of Wonka trusts the types. Every error names the file and the
problem. A `Config` holds:

- **Providers.** A table with a built-in name changes only the fields it
  sets.
- **Profiles.** Each `Profile` has a name, provider, model, effort, timeout,
  retries, and `efforts`. Fields a profile leaves out take `medium`, 120
  seconds, and 0 retries.
- **Roles.** A role, or `default`, maps to its `Profile`.
- **Step limits.** `max_agent_steps` maps a role, or `default`, to its limit;
  `default` is 20 when unset.
- **Typed sections.** `[github]` becomes `GitHubSettings`: the `GitHubHost`
  of `url`, the `org` and `repositories` that `work` takes, the label, branch
  prefix, draft mode, squash, skipped checks, trusted associations and
  logins, the bot run limit, `AppCredentials` or none, and the commit email
  domain, which may not be set with an App. `[apply]` becomes
  `ApplySettings` and `[paths]` becomes `Paths`; a relative path is
  relative to the file's folder.

Retired sections are refused with a message naming the old section and where
its settings go now: `[models]`, `[default]`, and `[roles.<role>]` tables,
which profiles replaced, and `[implement]`, now `[apply]`.
`settings.py` reads the file for each accessor, such as
`max_rounds()` or `prefix()`, and refuses the variables that held settings
before the file existed, naming where each one went.

### Resolving a role's model

A model reference, in `[roles]` or `WONKA_MODEL`, resolves in this order:

1. A profile from the file.
2. `<provider>:<model>`, when the part before the first `:` is a known
   provider. The rest is the model, so `ollama:qwen3:8b` sends `qwen3:8b`. It
   runs with the built-in tuning.
3. For `WONKA_MODEL` only, a guess by name: `claude*` is `anthropic`,
   `mimo-*` is `mimo`, `kimi-*` and `moonshot-*` are `moonshot`, `deepseek-*`
   is `deepseek`, and anything else is `openai`. Names inside the file are
   never guessed.

`settings.model_settings` gives each role the profile of its line in
`[roles]`, else `WONKA_MODEL`, else `default` in `[roles]`, else
`gpt-5.6-Terra`. Every tuning setting comes from that one profile, so no
setting outlives a move to another profile. The step limit is the role's in
`[max_agent_steps]`, else its `default`. `ModelSettings.profile` keeps the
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

`anthropic`, `openai`, `mimo` (Xiaomi MiMo), `moonshot` (Moonshot AI's
Kimi), `deepseek`, and `ollama` (a local server) are built in. Adding a
provider is a table in the config file, not code.

`deepseek` speaks DeepSeek's Anthropic-compatible API. Once a request carries
tools, DeepSeek refuses every later request that does not send back the
model's reasoning; the Anthropic client sends it back as thinking blocks,
while the OpenAI client drops it. The provider caps an answer at 65,536
tokens, sent as `max_tokens`, because the Anthropic client would otherwise cut
an unknown model at 4,096 tokens, reasoning included.

`ModelSettings` holds a provider, a model name, a reasoning effort (or none,
to leave the field out), a timeout, and a step limit.
`ModelFactory.create` builds the LangChain chat model for one of them,
choosing the client by the provider's API.

**Reasoning effort.** `reasoning_effort` takes the levels in `models.EFFORTS`
(`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`) for every
provider. Each model is sent its own name for the level: `Profile.effort`
applies the profile's `efforts` first, then `Provider.effort` renames the
levels the provider lacks to the nearest one it has, rounding up. Moonshot
and DeepSeek lack some levels through their built-in `efforts`, and Anthropic
through its API.

**Retries.** The SDKs' own retries are off, so every retry is Wonka's and is
logged. A request the provider refuses as busy, a `ModelRateLimitError` or
`ModelAPIError`, is retried `max_retries` times. A 429 whose type or code
names a quota is not retried, since the account's credit or quota is spent.

### Before any work

`cli.py` loads `.env`, refuses retired variables, reads the config file, and
checks that the keys of the models a command uses are set and not empty:

| Command | Keys checked |
| --- | --- |
| `plan` | The plan role's |
| `apply`, `work`, `serve` | Every role's |
| `status`, `clean` | None |

All of this happens before anything is cloned or any model is called.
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

**The base branch** is the branch work starts from and pull requests target:
`[github]` `base_branch`, or the remote's default branch when unset.
`Repository` takes it when it is built, so every operation relative to it
uses it without callers naming a branch: creating the issue's branch,
updating the branch, the diff, the changed files, the commits ahead, the
squash, and the baseline tree. All of them compare with the remote base
branch. `require_base` fails when the fetched remote lacks it. The pull
request targets it, and the requests of the rebase, review, and
implementation agents and the fallback commit subjects name it. The process
wrapper also runs `git ls-remote --symref ... HEAD`, to find the default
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
is aborted and reported. Opening an existing clone aborts a rebase or merge
an interrupted call left in it.

### GitHub API

`GitHub` wraps `gh api`. It:

- reads an issue with its comments, adds a comment, and takes a label off an
  issue;
- finds or creates a pull request (a draft by default), and turns one into a
  draft or marks it ready, through GraphQL, which the REST API lacks;
- reads a pull request's conversation comments, file comments, and review
  summaries;
- edits a conversation comment and adds a reaction, through the issue comment
  endpoints, which serve a pull request's conversation too;
- replies in the thread of a file comment, and reads and resolves review
  threads, through GraphQL, since REST does not show threads;
- reads a pull request's state with one GET: a non-null `merged_at` means
  merged, otherwise the API's open or closed state stands;
- reads the check runs of a commit and, for a failed GitHub Actions job, its
  log, with timestamps removed and cut to the 4,000 characters before its
  last `##[error]` line, since the steps after a failure say nothing about it.

The branch is pushed to the issue's own repository, and its pull request is
opened there. Forks are out of scope by decision: Wonka is for repositories
its user can push to.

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
never appears in Wonka's own environment, arguments, the step log, `log.json`,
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
guide. Each issue has its own clone, so issues of one repository share no
state. Beside the issue folders, each repository has:

- `lessons/`, the lessons every issue of the repository reads;
- `baseline`, the base-branch tree whose tests last passed.

`IssueWorkspace.all` finds only direct numeric issue folders, in sorted path
order. It skips `lessons/`, other names, and symbolic links, so no caller
follows a link out of the workspace.

### The lock

`plan`, `apply`, and `clean` keep a `run.lock` in the issue's folder, holding
their process id, while they work, so two commands never change one issue at
once. A lock whose process no longer runs is taken over. `work` and `serve`
hold the lock for a whole step and call the unlocked forms, `plan_held` and
`apply_held`.

### The log

`log.json` is the issue's status and the state `apply` resumes from. It is
replaced atomically after every agent step and every phase change. A log with
another `version`, or JSON that is not an object, is rejected.

```json
{
  "version": 1,
  "repository": "acme/widgets",
  "issue": {"url": "...", "number": 42, "title": "Add a feature"},
  "branch": "wonka/42-add-a-feature",
  "status": "pr_open",
  "updated_at": "2026-10-14T10:05:40+00:00",
  "plan_sha256": "...",
  "head_commit": "...",
  "ci_reviewed_commit": "...",
  "pull_request": {"number": 7, "url": "..."},
  "criteria": [{"criterion": "...", "met": true, "evidence": "..."}],
  "addressed_comments": [
    {"kind": "review_comment", "id": 1, "updated_at": "...", "action": "addressed"}
  ],
  "planning": [
    {
      "model": "anthropic:claude-opus-5-5",
      "usage": {},
      "started_at": "...",
      "finished_at": "..."
    }
  ],
  "runs": [
    {
      "run": 1,
      "trigger": "plan",
      "started_at": "...",
      "finished_at": "...",
      "outcome": "published",
      "baseline": {"started_at": "...", "finished_at": "..."},
      "model_calls": [
        {
          "purpose": "pull_request",
          "model": "anthropic:claude-opus-5-5",
          "usage": {},
          "started_at": "...",
          "finished_at": "..."
        }
      ],
      "refactor": {
        "round": "refactor",
        "model": "anthropic:claude-opus-5-5",
        "outcome": "applied",
        "report": "...",
        "started_at": "...",
        "finished_at": "..."
      },
      "lessons": [
        {"kind": "implement", "lesson": "- Always run `ruff format`. (#42)"}
      ],
      "rounds": [
        {
          "round": 1,
          "input": "plan",
          "model": "anthropic:claude-opus-5-5",
          "tool_calls": [{"tool": "write_file", "path": "src/app.py"}],
          "usage": {},
          "started_at": "...",
          "finished_at": "...",
          "report": "...",
          "tests": {
            "exit_code": 0,
            "output_tail": "",
            "started_at": "...",
            "finished_at": "..."
          },
          "review": {
            "model": "ollama:qwen3-coder",
            "passed": true,
            "criteria": [],
            "tool_calls": [],
            "usage": {},
            "started_at": "...",
            "finished_at": "..."
          }
        }
      ]
    }
  ]
}
```

**Issue fields:**

| Field | Meaning |
| --- | --- |
| `status` | `new` (started by `work` before planning), `planned`, `rebasing`, `implementing`, `testing`, `reviewing`, `refactoring`, `publishing`, `failed`, `pr_open`, `merged`, or `closed` |
| `plan_sha256` | The plan the last run worked on, to detect an edited plan |
| `addressed_comments` | Comments already handled, with their edit time and whether each was `addressed` or `skipped` |
| `criteria` | The latest verdicts; with the last round's `tests`, what is still open |
| `ci_reviewed_commit` | The commit whose failed checks a run already worked on, so a failure that cannot be fixed does not start a run on every call |
| `draft_state` | The state Wonka last gave the pull request, `draft` or `ready`, or `manual` once a person changed it |
| `squashed` | True once the branch was considered for a squash, so it never is again |
| `bot_runs` | Runs in a row started only by bots' comments |
| `bot_stop` | `stopped` once `bot_runs` reached `max_bot_runs`, then `announced` once `work` took the label off and said so; both clear when the count resets |
| `status_comment_id` | The comment `work` edits to show the issue's status |
| `notice` | The last thing a notice asked a person to act on, so each is asked about once |
| `approved_plan_sha256` | The plan `/wonka apply` approved, or that `work` last implemented |
| `retry_after_run` | The number of runs when `/wonka apply` came, which lets `work` try again after a run that did not finish |
| `cancelled` | Set by `/wonka cancel`, cleared by `/wonka apply` and `/wonka plan` |
| `commands` | The `/wonka` comments acted on: kind, id, name, and `done` or `refused` |
| `planning` | One entry per `plan` call, refused and failed calls included, with its model and token usage |

**Run fields:**

| Field | Meaning |
| --- | --- |
| `trigger` | `plan`, `resume`, `plan_updated`, `pr_comments`, `ci_failures`, or `conflicts` |
| `outcome` | `published`; `stalled` (published unfinished after a round changed no file); `failed` (rounds or conflict attempts ran out); `cancelled` (by `/wonka cancel`); or `error`, with an `error` message |
| `failure` | What a run that did not finish last failed on |
| `ci_failures` | The names of the failed checks the run was given |
| `rounds` | One entry per round; a round's `input` is the trigger, `test_failures`, or `review_failures` |
| `rebase` | One entry per attempt of the rebase agent: the commit, its subject, the conflicted files, the attempt number, the model, tool calls, usage, report, and whether no marker was left; absent when the update was clean |
| `refactor` | The fields of a round plus an `outcome`, `applied`, `reverted`, or `nothing`; absent when the step did not run, and `null` while it runs or after a call died in it |
| `lessons` | The lessons the run learned, with their kind; absent when it learned none |
| `model_calls` | The plain model calls: `triage`, `pull_request`, `commit`, `reply`, and `lessons` |
| `baseline` | The times of the baseline test run; absent when it was skipped |

**Common fields.** `model` is the `<provider>:<model>` a step used.
`tool_calls` summarise each call by tool and arguments, without file
contents; a review's `record_criterion` calls are one entry with their count
in `calls`, since its `criteria` hold the verdicts. `usage` is token usage by
model. `started_at` and `finished_at` are UTC times, recorded by runs,
planning entries, implementation agents, tests, reviews, refactors, rebase
attempts, and model calls. A step that raised still records its finish; a
step a call died in keeps its start and no finish.

**Compatibility.** Logs from before steps had times lack them and load
unchanged. A version-1 log whose `planning` is a single object is read as a
one-element list, and its version stays 1. `plan` refreshes only the issue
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
   repository, before any model is called. A clone on the default or base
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
   Acceptance criteria, Documentation, and Risks and open questions, with at
   most eight acceptance criteria, since the review judges each. Only after a
   plan is saved does a new log's status become `planned`.
6. Print the plan's path.

A plan whose first line is `## Refused` means the agent refused the issue:
its purpose breaks the security rules, is mostly deletion, or has nothing to
do with the repository. The plan is kept so a person can read the reason and
replace it, and `plan` prints the reason to stderr and exits 1.

## `apply`

Input: the `plan.md` in an issue's folder; the folder's `log.json` names the
issue. A plan that refuses its issue is an error before anything else.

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

A `merged` or `closed` state is saved as the log's status, printed with its
URL and recovery guidance, and ends the call with exit 0 before anything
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
   `branch_prefix`, marks the branches Wonka may rebase and force-push, so a
   branch someone else made for the issue outside it is never adopted. An
   existing branch is checked out and pulled; a new one starts from the
   up-to-date base branch. A remote branch still at the log's `head_commit`
   is pulled only when the local branch is behind it: it holds nothing new,
   and the local branch may be that work rebased by a call that pushed
   nothing, which replaying onto the old commits would set in conflict with
   itself.
3. **Update the branch** with the base branch, as `[github]` `branch_update`
   says: rebase onto it (`rebase`, the default), or merge it in (`merge`)
   with a merge commit under Wonka's identity. A merge keeps the commit
   pushed before as an ancestor, so the next push needs no force. An update
   that conflicts is aborted, leaving the branch as it was, and the run
   [resolves it](#resolve-conflicts).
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
| No previous run | `plan` |
| `plan.md` differs from `plan_sha256` | `plan_updated` |
| Status is not `pr_open`, or the clone has uncommitted changes | `resume` |
| New or edited comments that ask for something | `pr_comments` |
| Failed checks on the pushed commit | `ci_failures` |
| The branch conflicts with the base branch | `conflicts` |
| None of the above | No run: mark a green draft ready (see [Drafts](#drafts)), print the pull request URL, and exit 0, saying so when checks still run |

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
among them, to the repository's `baseline` file. A later call for any issue of
the repository whose base branch has the same tree skips the baseline. Every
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
   limit keeps its changes, and the round goes on.
2. **Test.** Run the full pytest suite. A failure or timeout starts the next
   round without a review, since the round fails whatever the review finds.
3. **Review.** Run the review agent: a separate agent with its own prompt,
   conversation, and model, the read-only tools, and
   `record_criterion(criterion, met, evidence)`. It receives the plan, the
   diff against the base branch, the guidelines, the review lessons, and the
   audit log, which its prompt treats as a guide to where to look, not as
   evidence. An unmet criterion starts the next round.
4. **Stall check.** A round that fails its tests or review without changing
   any file ends the rounds: the `git write-tree` hash of the working tree is
   the same before and after its agent, so more rounds would most likely fail
   the same way. When the branch differs from the base branch or has a pull
   request, the work is committed and published without a refactor, as a
   draft whatever `draft` says, with a description that says it is unfinished
   and lists what still fails. The outcome is `stalled`, `status` becomes
   `pr_open`, no lessons are learned, and the call exits 1. Otherwise the run
   fails as when the rounds run out.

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
covers gets an unmet one. A review with no verdict at all, or cut short by its
step limit, gets an unmet verdict naming the reason, so the round fails and
the audit log says why. A pull request whose last run did not publish is never
marked ready.

**Cancellation.** `apply/cancel.py` snapshots the conversation comments of the
issue and its pull request, by revision, before triage and the baseline.
Checks before and after each round, between conflict attempts, and before
committing or pushing look for a new trusted `/wonka cancel` that is not in
`commands`. Comparing revisions avoids relying on local or GitHub clocks.

A cancel raises `CancelledError`. The run records the outcome `cancelled`
and restores status `pr_open` or `planned`, so later command processing can
still read the pull request's conversation; `work` then acknowledges the
command and records the hold. Conflict resolution aborts its git update
before passing the cancel on. Nothing more is committed or pushed.

### Commit

Once the tests pass and every criterion is met:

- **Without a pull request,** one `pull_request` model call writes the title
  and a description that follows the repository's pull request template when
  it has one (in `.github/`, the root, or `docs/`). The title is the commit
  message, so it follows the guidelines' format, or Conventional Commits
  without guidelines. `(#<number>)` is added to a title that does not name
  the issue, and `Closes #<number>` to a description without it.
- **With a pull request,** one `commit` model call writes the message, from
  what the commit is for (review comments, failed checks, conflicts, or an
  update of the work), the issue, the guidelines, the files it changes, and
  the implementer's report.

`commit.py` accepts a subject line only when it is not empty, has at most 100
characters, and, without guidelines, follows Conventional Commits. Otherwise
it falls back:

| Commit | Fallback |
| --- | --- |
| The pull request's title | `feat: <issue title>` |
| Review comments | `fix: address review comments (#<number>)` |
| Failed checks | `fix: make CI pass (#<number>)` |
| Conflicts | `fix: resolve conflicts with <base branch> (#<number>)` |
| An update of the work | `feat: update implementation (#<number>)` |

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

An error that ends the call during the refactor leaves its changes
uncommitted; the next call discards them when it opens the clone.

### Publish

**Push.** A push that only adds commits is a plain one. When the update
rewrote history, the push is forced with
`--force-with-lease=<branch>:<commit>`, naming the remote commit last fetched,
so it is refused if anyone pushed since. Without a pull request, open one, as
a draft unless `draft` is `never`, and record its `draft_state`. A sentence
about the refactor is added to its description when one was applied.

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
started it. The thread of each comment answered `changed` is resolved when it
is still open and the setting is `always`, or `bots` (the default) and a bot
started it. A declined comment's thread stays open.

A reply, a thread read, or a resolution that fails is printed and the run goes
on. The comments are added to `addressed_comments` either way, so they are not
taken up again. After a run that was given failed checks, their commit is
recorded as `ci_reviewed_commit`; no reply is posted for them.

### Learn

Once the run is recorded as `published` and its URL printed, the run learns
[lessons](#lessons). An error there ends the call like any other, but the run
stays published; only its lessons are lost.

### When a run does not finish

- When the rounds run out, status becomes `failed`, what still fails is
  printed, nothing is pushed, and the call exits 1.
- Any error marks the run's outcome `error` and is raised again.

## Drafts

`apply/draft.py` keeps the pull request's draft state as `[github]` `draft`
says:

| `draft` | Behavior |
| --- | --- |
| `until-green`, the default | Managed as below |
| `always` | Opens as a draft; Wonka never changes it |
| `never` | Opens ready for review; Wonka never changes it |

With `until-green`:

1. **Ready when green.** When a call finds nothing to do and every check on
   the head concluded `success`, `neutral`, or `skipped` (checks that
   `skip_checks` names never count), or there are none, a draft is marked
   ready. Never in the call that pushed, since CI may not have registered its
   checks yet. A token that cannot read checks never sees them pass, so the
   pull request stays a draft.
2. **Squash once.** With `[github]` `squash`, the first time only, the commits
   since the base branch, merges included, are first folded into one titled
   like the pull request, force-pushed with a lease, and recorded as
   `head_commit`. Its files are those whose checks passed, so it is marked
   ready without waiting for new checks. A branch of one commit, one with a
   commit by another author, or one whose files in the clone differ from the
   head whose checks passed, is left as it is.
3. **Draft while working.** A run that starts on a ready pull request turns
   it back into a draft first, until a later call finds its new commit green.
4. **Hands off once changed.** Before changing anything, Wonka compares the
   pull request's state with `draft_state`. When they differ, a person
   changed it: `draft_state` becomes `manual`, and Wonka never changes the
   state again.

## Lessons

### Files

`lessons.py` reads and appends the files in a repository's `lessons/`
folder, one per kind:

| File | Read by |
| --- | --- |
| `implement.md` | The agents that plan, write, and refactor code |
| `review.md` | The review agent |

A lesson is a line matching `- Always …` or `- Never …`. Every other line is
ignored, so people can edit the files freely. Each lesson reaches an agent
inside a `<lessons kind="…">` fence.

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
of those runs. The prompt asks for at most three new lines; for `covered:`
followed by the existing lesson or guideline when one already says what a
candidate would; and for no lesson that contradicts the guidelines.

Wonka keeps only `- Always` and `- Never` lines of at most 200 characters
whose words differ from every existing lesson, at most three, and adds
`(#<issue>)` to each. They are appended in one write, so two `apply` calls on
one repository cannot lose each other's lessons, and people's edits are kept.
The count and file are logged at INFO, each lesson at DEBUG, and every lesson
is recorded in the run's `lessons`. A run without evidence makes no call.

### Compiling

Before learning, a file with no room for three more lessons is compiled:

1. `Lessons.compilation` picks the lessons Wonka learned (ending `(#<issue>)`
   or `(compiled)`), except the newest 20. A person's lessons are never
   picked.
2. One model call with the `compile_lessons.md` prompt gets them, the lessons
   that stay, and the guidelines, and rewrites them as at most half as many.
3. `Lessons.compile` accepts the answer only when every line is a valid
   lesson, there are no more than allowed, and the file has not changed since
   the lessons were picked. Otherwise the file stays as it is.
4. It appends the replaced lessons to `<kind>.archive.md`, which no agent
   reads, then writes the file through a temporary file and a rename, with the
   compiled lessons, each ending `(compiled)`, where the oldest replaced one
   was, and every other line unchanged.

Both outcomes are logged at INFO. A file still at 40 lessons afterwards gets
no learning call, and a message asks the user to prune it.

## `work`

### Choosing repositories

`work` takes its repository argument, else `[github]` `repositories`, else
`[github]` `org`; with none of them it exits 1, naming both settings. The
config parser has already refused a `repositories` entry that is not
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

Each repository keeps its own workspace folders and lessons. Its open issues
with the `[github]` `label` are taken oldest first; pull requests, which
GitHub lists as issues too, are left out. The label is the only filter, so
only people who can label issues decide what Wonka works on. Issues are taken
in turn, and every agent reads the lessons afresh, so a lesson learned on one
issue applies to the next.

### Skipping an issue

An issue is skipped, without counting a failure, when:

- **It is blocked.** The listing's dependency summary gives each issue's
  blocker count. Only for a nonzero count are its blocking issues read; open
  ones are printed, as a number in the same repository or a URL in another.
- **The pull request limit is reached.** With `[github]`
  `max_open_pull_requests` set, the repository's open pull requests are listed
  once, and those on a `<prefix><number>-...` branch mark their issue as in
  review. An issue not in review prints `Waiting:` while that many are open.
  An issue whose step leaves an open pull request joins them.

### One issue's step

Holding the issue's lock for the whole step, `work`:

1. Starts the issue's log, with status `new`, the first time it takes it.
2. [Carries out its new commands](#commands).
3. Decides the next step, the first that applies:

   | Situation | Step |
   | --- | --- |
   | `cancelled` is set | Skip, and say so |
   | No `plan.md` | Run `plan` |
   | The plan refuses the issue | Skip and print the reason, until a person replaces `plan.md` or comments `/wonka plan` |
   | `require_approval` (the default), and the plan's hash is neither `approved_plan_sha256` nor the `plan_sha256` a run implemented | Wait for `/wonka apply`; an edited plan needs a new one |
   | The last run failed, or the last two ended unfinished, and `plan.md` still has the hash they recorded | Skip and say so, since another call would most likely fail the same way, until the plan is edited, `apply` runs by hand, or `/wonka apply` comes after the last run |
   | Otherwise | Record the plan's hash as `approved_plan_sha256` and run `apply`, which decides whether there is anything to do |

   When the `apply` run ends `cancelled`, the new commands are carried out
   again, so the cancel that ended it holds the issue at once.
4. [Shows the outcome](#status-comment) in the issue's status comment.
5. When the log has `bot_stop` `stopped`, takes the issue's label off,
   comments once on the pull request with the reason and how to continue,
   and records `announced`. A label that cannot be removed, such as with a
   token that may only read issues, is printed and does not lift the stop.

`work` prints `Issue <url>` before each issue, then what `plan` and `apply`
print for it. It keeps no state of its own: what each issue needs comes from
its folder.

### Commands

`work/commands.py` reads the conversation comments of the issue, and of its
open pull request, that are not yet in `commands`. A comment is a command when
its first line starts with `/wonka`, its author's association is in
`[github]` `trusted_associations`, and it carries no reply marker. Logins
trusted only through `trusted_logins` cannot command. Commands run in the
order they were written, each reacted to with 👀, then 👍, or 😕 with a reply
saying why.

| Command | Effect |
| --- | --- |
| `apply` | Records the plan's hash as `approved_plan_sha256`, sets `retry_after_run`, and clears `cancelled` |
| `plan [guidance]` | Plans again at once, with the rest of the comment fenced as guidance at the end of the planning request; clears the approval and `cancelled` |
| `cancel` | Sets `cancelled`. A `plan` or `apply` written before a later unhandled `cancel` is refused |
| `help`, or an unknown command | Replies with the list of commands |

A `/wonka` line in a file comment or a review summary is not acted on: it gets
one reply in the conversation and is recorded as `refused`.

### Status comment

`work/status.py` posts one status comment per issue, marked
`<!-- wonka:status -->`, and edits it in place afterwards. It shows the
issue's status, the plan, each acceptance criterion as met or unmet, the pull
request, the end of the last failure, and the next command. Editing notifies
no one, so when a person has to act (a plan to approve, a refused plan, a run
that did not finish, or a failed step) a short notice is also posted, unless
`notice` shows the same was asked before. A failure to post or edit is printed
and the step goes on.

### Failures and exit code

A failure that concerns one issue is printed to stderr, and the next issue is
taken: a `git` or `gh` error (reading blockers included), a held lock, a
failing baseline, a step limit, or a model timeout. Other model errors, such
as a rejected key or a rate limit, would fail every issue, so they stop the
command with the usual CLI error. `work` exits 1 when any issue failed, and 0
otherwise.

## `serve`

`serve/command.py` runs a standard-library `ThreadingHTTPServer` on `[serve]`
`address`, with a `StepQueue` and one worker thread. It needs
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
event and, per issue, whether its step was queued, already waiting, or
cancelled.

### Routing

`Router.route` reads only the event's name and, from the payload, the
repository's `full_name` and default branch, the action, the label's name,
issue and pull request numbers, issue labels, a comment's id, head branches,
and commits:

| Event | Read from the payload | Issues |
| --- | --- | --- |
| `issues` | action `labeled`, the label's name, the issue's number | The issue, when the label is `[github]` `label` |
| `issue_comment` on an issue | action `created` or `edited`, the issue's number and labels | The issue, when it carries the label |
| `issue_comment` on a pull request | the action and the pull request's number; its head branch is read from GitHub | The issue the branch names |
| `pull_request_review`, `pull_request_review_comment` | the action, unless `deleted`, and the head branch | The issue the branch names |
| `check_suite` | action `completed`, its head commit, and each pull request's head branch and commit | The issue of a pull request whose head is that commit |
| `push` | `ref` and the default branch | With `ref` the base branch, the labelled issues with an open pull request, from GitHub |

A branch names an issue when it is `<branch_prefix><number>-...`.

### The queue

Each issue joins the queue unless it already waits there, so a burst of
deliveries starts one step, and an issue added while its step runs gets
exactly one more. The worker takes waiting issues one at a time, in order, and
runs `work.command.step`: one issue of `work`, with its blockers always looked
up. A step's failures are printed as `work` prints them, and any other
exception is printed too, so the server goes on.

**Cancels.** For a comment delivery not yet handled, the router reads the
comment from GitHub and checks that it is a trusted conversation
`/wonka cancel`. `StepQueue.cancel` then takes the issue out of the queue and
schedules a commands-only task, which the worker runs before ordinary steps:
it acknowledges the hold and updates the status comment without starting an
`apply` step. A running step finds the cancel itself; the commands task waits
for its lock. A replayed delivery of a handled cancel removes nothing.

## `status` and `clean`

Both read the issue folders `IssueWorkspace.all` finds.

**`status`** prints a table with a row per folder: `<owner>/<repository>#<number>`,
the recorded status, the pull request URL when there is one, how long ago the
log's `updated_at` was, and the sums of `input_tokens` and of `output_tokens`
over every usage entry in the log. It leaves out `merged` and `closed` issues
unless `--all` is given. It reads only
the local logs and never builds a GitHub client or a model. A missing or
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
4. Only `merged` and `closed` delete: the state is written to the log's
   `status`, keeping its `updated_at` so `status` shows when work last
   happened, then `repo/` is deleted, keeping the log, plan, and report; with
   `--purge`, the whole folder. Open pull requests and lookup failures never
   delete.

Each deleted path is printed, and `Nothing to delete.` when there are none.
`clean` never looks at the issue's state or deletes branches.

## `setup`

`setup/command.py` is the guided first run, and `setup/prompts.py` asks its
questions: `Menus`, built on `questionary`, on a terminal, and `Lines`, plain
`input()` prompts, when standard input or output is piped. It edits:

- the config file `settings.config_path()` names, started from the packaged
  `config.example.toml` when there is none;
- `~/.wonka/.env`, started from the packaged `.env.example` and created with
  mode 0600.

It changes only the settings whose answers differ, one line each in place,
keeping every other line and comment, and validates the result with
`load_config` before replacing the file. Interactive setup asks every
question first, then shows every change and writes only after one
confirmation, so an interrupt leaves the files untouched; with
`--non-interactive` the options are the confirmation, so a server can run it
again. Keys go only to `~/.wonka/.env`,
never to the config file or standard output.

`gh auth login` runs through `process.attached`, on the terminal, because it
prompts; `gh repo list` and `gh label create` run through `process.run`.
Setup ends with `doctor.local_checks`, the checks `wonka doctor` starts with,
and on request `doctor.model_probes`, the request `wonka doctor --models`
sends. Both examples
ship inside the wheel's `wonka` package (`force-include`) and are read with
`importlib.resources`.

`cli.py` loads `~/.wonka/.env` after the `.env` found from the working folder,
through `settings.load_home_env()`, which sets only variables still unset or
empty, so an empty key from `.env.example` hides nothing. Setup calls it again
after writing a key, so its checks and the command it was offered from see
the key. For `plan`, `apply`, and `work` on a terminal, when
`setup.command.needs_setup()` finds no config file, no key for the model, or
no GitHub login, Wonka offers `wonka setup`, then goes on. Without a terminal
the usual errors stand.

## `doctor`

`doctor/command.py` runs independent checks and prints each as `PASS`,
`FAIL`, or `NOT VERIFIED`, collecting failures rather than stopping at the
first. Any failure exits 1. Unlike other commands, it skips the key checks
before work and reports config and retired-setting errors as lines. A retired
variable gets a line only when it is set, roles that resolve the same share
one line, and a closing line counts the results. Known GitHub and provider
credentials are redacted from every line and debug message.

| Checks | What they do |
| --- | --- |
| Local, always | Tools, `.env`, the config file, the GitHub identity, the workspace, prompt overrides, retired variables, and each role's model |
| Models, with `--models` | One minimal request per distinct provider and model, through `ModelFactory`, with one no-op tool offered but not forced, since Wonka's agents never force a tool and Moonshot refuses a forced tool while thinking. Only an answer that calls the tool passes. Missing keys, rejected credentials, unknown models, timeouts, and missing tool calls are separate failures. Without the flag, no model client is built |
| Repository, with a URL | Reads the issue and comments, lists pull requests and check runs, finds the default branch with `ls-remote`, checks that `[github]` `base_branch` exists, and reads the base branch's check runs and its `uv.lock`, base64-decoded, through the contents API |

Repository checks never clone or run repository code and never create or
change an issue folder. An App installation failure gives the installation
link and leaves the checks that depend on it not verified. Pushing and
opening pull requests are always not verified, since the checks are
read-only.

## Agents and tools

### Running an agent

`agent.py` builds every agent and reports its tool calls and token usage after
each step, including when it ends with an error.

The role's `max_agent_steps` is the only limit on a run, passed unchanged as
LangGraph's `recursion_limit`. A model decision is one step, and running that
decision's tool calls is one more. The agent must finish before the limit, so
one tool round and a final answer, three steps, need a limit of four. An agent
that reaches it raises `StepLimitError`. Each agent's system prompt ends with
its limit and the tool-calling turns it leaves, so the agent can keep its last
turns for its checks and its report.

### Roles

Each agent and plain model call belongs to a role, which gives its model and
settings and names its prompt file:

| Agent or call | Role | Tools |
| --- | --- | --- |
| Planning agent | `plan` | Read-only |
| Implementation agent | `implement` | Read-only and editing, plus `run_command` |
| Review agent, also after a refactor | `review` | Read-only, plus `record_criterion` |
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
| `read_file(path, start_line)` | Read-only | Returns a text file from a line on |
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
`guidelines`) and escapes the `<` of any of those tags inside it, so the text
can neither close its fence nor forge another one, such as a maintainer's
comment. Other angle brackets are kept, so code reads as written, and
attribute values are escaped.

Untrusted text includes issue text, review comments, CI output, plans,
reports, the audit log, lessons, and repository files. Two kinds need more:

- **Guidelines** are the repository's own files. They are read only from a
  fixed list of paths (`AGENTS.md`, `CLAUDE.md`, and `CONTRIBUTING.md` at the
  root, in `.github/`, or in `docs/`, and `.github/copilot-instructions.md`),
  never through a link, cut at 20,000 characters in all, and fenced. The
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
- A GitHub App's installation tokens never enter Wonka's own environment, so
  they are withheld as `GH_TOKEN` is.

Credentials stored in files, such as a `gh auth login` session or a GitHub
App's key file, are still readable by that code. An App's key acts on every
repository the App is installed on.

### Webhooks

- `wonka serve` acts only on deliveries signed with `WONKA_WEBHOOK_SECRET`.
  The signature is checked before the body is parsed.
- A signed payload is still untrusted. It only chooses which issues get a
  step, and which comment to read back from GitHub to recognise a
  `/wonka cancel`. The step reads the issue, its comments, and its pull
  request from GitHub, so a delivery cannot put text in front of a model.
- `serve` speaks plain HTTP on a loopback address by default; TLS and a public
  URL belong to a proxy or tunnel in front of it.

### Releases

Releases go to PyPI as `wonka-factory` through
`.github/workflows/publish.yml`, which only a pushed `v*` tag starts:

1. `build` checks that the tag is `v` plus the version in `pyproject.toml`,
   builds the sdist and wheel with `uv build --no-sources`, and uploads
   `dist/` as an artifact. Nothing else builds.
2. `publish-to-testpypi`, then `publish-to-pypi`, download that artifact and
   upload it with `pypa/gh-action-pypi-publish`, which attaches PEP 740
   attestations, so PyPI gets exactly the files TestPyPI got.

The boundaries:

- Uploads use Trusted Publishing: PyPI trusts an OIDC token GitHub mints for
  this workflow and environment, so the repository stores no PyPI token and no
  step reads a secret.
- The workflow's default permission is `contents: read`. Only the two publish
  jobs get `id-token: write`, and they run no code from the repository, only
  the download and upload actions.
- Each checkout sets `persist-credentials: false`, so no token stays in the
  build's git config.
- `publish-to-pypi` runs in the `pypi` environment, whose required reviewers
  approve every release after TestPyPI took it.

The `package` job of `ci.yml` builds the same way on every pull request,
checks the metadata with `twine check --strict`, and runs `wonka --version`
and `wonka --help` from the wheel alone, so a file missing from it, such as a
prompt, fails before a release. `wonka --version` reads the installed
package's metadata.

## Error handling

Errors go to stderr. The step log and the result, a plan path or pull request
URL, go to stdout, the result last. Unexpected errors propagate without
custom recovery.

| Condition | Behavior |
| --- | --- |
| An invalid config file, or `WONKA_CONFIG` naming a missing file | CLI error naming the file and the problem |
| A reasoning effort outside `models.EFFORTS` and `false`, or `efforts` renaming a level outside it | Config error naming the table |
| A retired variable is set, such as `WONKA_MAX_ROUNDS` | CLI error naming the setting that replaces it |
| A provider's key is missing | CLI error before any model client is built |
| A model is unavailable to the key | CLI error pointing to `WONKA_MODEL` or the config file |
| A rate limit or spent quota | CLI error: retry later, or check billing |
| Anthropic's credit balance is too low | CLI error: buy credits or upgrade the plan; other invalid requests show the provider's message |
| A rejected key, a timeout, an unreachable provider, or a server failure | CLI error; running `apply` again continues from the log |
| Any other model error | The provider's message |
| The tests fail before any change, or pytest is missing | CLI error before a run starts |
| A `git` or `gh` command fails, is missing, or times out | CLI error with the command's message |
| The planning agent reaches its step limit | Exit nonzero with a CLI error; no plan is written. In `apply`, the limit ends the round, not the command |
| One issue fails in `work` | Printed; the next issue goes on (see [`work`](#failures-and-exit-code)) |

## Logging

Every command attaches a stdout handler to the `wonka` logger only, so
libraries stay quiet. Each module logs through its own
`logging.getLogger(__name__)`. INFO shows the step being worked on, and
`--debug` adds DEBUG, the full log.

| Level | Logged |
| --- | --- |
| INFO | Each status change and the start of runs and rounds, from `workspace.py`, so the step log follows `log.json`; each agent's start; the issue `plan` plans; installing dependencies and the baseline in `apply` |
| DEBUG | Every `git` and `gh` command, from `git/process.py`, with long arguments cut short; every tool call, without file content, and each agent's end with its token usage; each command's decisions: branch, pull request, triage, CI checks, test results, verdicts, commits, the refactor, draft changes, the reply, and the end of a run; doctor's redacted details |

Tokens are never command arguments, so none can appear in the log.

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

| Area | Covered |
| --- | --- |
| Workspace | Plan persistence, the issue workspace, the log, and the lock |
| Git and GitHub | The wrapper operations |
| `apply` | Triggers, rounds, publishing, and replies; the baseline; comment triage; failed, running, and stale CI checks |
| Refactor | The step, its revert, and discarding an unfinished one |
| Rebase and merge | Conflicts resolved commit by commit or in one merge, retried, or given up with the branch restored |
| Drafts | Ready only when every check passed, back to draft while a run works, hands off once a person changed it, each `draft` mode, the first-time squash, and `squash = false` |
| Guidelines | Which files are read, the cut, each agent and call receiving them, their verdict, and commit messages in the repository's format with their fallbacks |
| Lessons | When they are learned, de-duplication, the cap, appending, which agents receive them, and the lessons verdict |
| Security | Credential stripping, the security rules before every prompt, fencing and its escaping, refused issues in `plan`, `apply`, and `work`, and every review's security verdict |
| Tools | Scoped reads and writes, refused paths, each agent's tool set, running commands, and error reporting |
| Configuration | Provider selection, the config file and its errors, and each role's model and step limit |
| Setup | The guided run, the `~/.wonka/.env` it writes, the packaged examples, the first-run offer, and `--non-interactive` |
| `work` | Blockers, the pull request limit, approval, the status comment and notices, the commands and who may give them, and cancelling a running step |
| `serve` | Signatures, routing each event, the queue, and cancels |
| Trust and bots | Whose comments are read, and the bot run limit |
| Packaging | The built wheel and `wonka --version` |
| CLI | Its behavior |

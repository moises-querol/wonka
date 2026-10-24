# Wonka: Design

This document describes how Wonka is built: its modules, the steps each command
takes, the limits placed on the agents, and how failures are handled. What
Wonka does for its user, and how to install, configure, and run it, is in
[README.md](../README.md) and the [user guide](GUIDE.md), and is not repeated
here.

## Principles

- Six commands: `plan` and `implement`, `work`, which runs them for every
  labelled issue, local `status`, GitHub-backed `clean`, and read-only `doctor`
  diagnostics; one git wrapper, and packaged prompts.
- Planning, implementing, and reviewing are LangChain tool-calling agents that
  work on a clone. Wonka itself performs every git and GitHub operation.
- State lives in files: the clone, the issue's log, and the repository's
  lessons. Agents keep no conversation between runs.
- There is no custom tool dispatcher, output schema, LangChain graph, worktree,
  rollback, or sandbox.

## Technology

- Python and LangChain. A model runs on a provider, which speaks one of three
  APIs: OpenAI chat completions (`openai-chat`), the OpenAI Responses API
  (`openai-responses`), or the Anthropic Messages API (`anthropic`).
  `anthropic`, `openai`, `mimo` (Xiaomi MiMo), `moonshot` (Moonshot AI's
  Kimi models), and `ollama` (a local Ollama
  server) are built in; the config file adds others and names models.
- Settings live in the config file, TOML read with the standard library's
  `tomllib`, from `WONKA_CONFIG` or `~/.wonka/config.toml`. It is never read
  from a clone, since a clone's code is untrusted and the file decides which
  branches Wonka force-pushes. The environment holds only secrets,
  `WONKA_CONFIG`, and the `WONKA_MODEL` override. `config.example.toml` states
  every default, and a test keeps it equal to the code's.
- uv for package management; pytest for tests; Ruff for lint and format;
  pyright, in standard mode, for the types of `src` and `tests`. The log's shape is
  described with `TypedDict`s in `workspace.py`, so a misspelt key or a
  missing field fails the type check instead of a run.
- git and the GitHub CLI (`gh`) for repositories, issues, and pull requests.
- Prompts are packaged files in a `prompts` folder, not embedded in code.
  Commands read them only through `prompts.load(name)`, which returns
  `security.md` followed by the named prompt. Each file is taken from the
  user's prompts folder (`[paths]` `prompts`) when it has one of that name, so the
  security rules can be overridden like any prompt. Overrides must never be
  read from a cloned repository.
- Every piece of text Wonka did not write reaches a model through
  `prompts.fence(tag, text, **attributes)`, which wraps it in one of a fixed set
  of tags (`issue_title`, `issue_body`, `comment`, `plan`, `report`,
  `audit_log`, `ci_check`, `diff`, `changed_files`, `template`, `lessons`,
  `guidelines`) and escapes the `<` of any of those tags inside it, so the text
  can neither close its fence nor forge another one, such as a maintainer's
  comment. Other angle brackets are kept, so code reads as written. Attribute
  values are escaped.

## File layout

```text
src/wonka/
  __init__.py
  cli.py          # argument parsing, debug output, and error reporting
  settings.py     # accessors of the settings and each role's model settings
  config.py       # config file: providers, models, roles, and command settings
  models.py       # providers, resolved model settings, and the chat model factory
  workspace.py    # per-issue folder, its log, its audit view, and its lock
  lessons.py      # the repository's lessons: read, de-duplicate, append, fence
  guidelines.py   # the repository's own guideline files, fenced for a request
  bot.py          # the name and identity Wonka signs its work with
  agent.py        # agent runner and plain model calls shared by the commands
  spinner.py      # terminal spinner while a model request runs
  tools.py        # repository-scoped agent tools and the commands they allow
  environment.py  # runs the clone's own code: tests, linter, install, baseline
  plan/
    command.py    # the plan command
  implement/
    command.py    # branch, trigger, and the order of the steps
    work.py       # what the steps of one call share
    rounds.py     # implement, test, and review rounds
    comments.py   # new review comments and their triage
    ci_review.py  # failed and running CI checks of the pushed commit
    review.py     # review agent for the acceptance criteria
    refactor.py   # refactor of finished work, kept only if still passing
    rebase.py     # rebase onto the default branch, resolving its conflicts
    commit.py     # commit messages in the repository's own format
    publish.py    # commit, push, pull request, and reply
    draft.py      # when the pull request is a draft and when it is ready
    learn.py      # lessons from a published run that was blocked or reviewed
  work/
    command.py    # the next step of every labelled issue of a repository
  status/
    command.py    # offline inspection of every issue workspace
  clean/
    command.py    # deletion of idle workspaces with finished pull requests
  doctor/
    __init__.py   # doctor command registration
    command.py    # read-only local, model, and repository diagnostics
  git/
    process.py    # subprocess runner for git and gh
    account.py    # who Wonka acts as: the user of gh, or a GitHub App
    repository.py # local operations on one clone
    github.py     # issues, comments, and pull requests
  prompts/
    __init__.py   # load: security rules and a prompt; fence: untrusted text
    security.md   # the security rules every prompt starts with
    plan.md
    implement.md
    review.md
    refactor.md
    rebase.md
    triage.md
    pull_request.md
    commit.md
    reply.md
    lessons.md
docs/
  GUIDE.md        # user guide: commands, configuration, GitHub access, safety
  DESIGN.md       # this document
install.sh        # checks and installs dependencies, then the wonka command
config.example.toml # every setting of the config file, with its default
terraform/        # one EC2 instance, ready for Wonka; no secrets, no IAM role
  main.tf         # the whole deployment; Wonka is cloned by hand over ssh -A
tests/
  conftest.py     # fixtures: local remotes, a fake GitHub, fake agents
  helpers.py      # the fakes and small helpers the tests import
  test_cli.py
  test_models.py
  test_config.py
  test_agent.py
  test_plan.py
  test_prompts.py
  test_tools.py
  test_environment.py
  test_git_repository.py
  test_git_github.py
  test_git_account.py
  test_workspace.py
  test_status.py
  test_clean.py
  test_doctor.py
  implement/      # one test file per module of the implement command
    conftest.py
    test_command.py
    test_rounds.py
    test_comments.py
    test_ci_review.py
    test_publish.py
    test_draft.py
    test_refactor.py
    test_rebase.py
    test_roles.py
    test_learn.py
    test_guidelines.py
  test_lessons.py
```

Every process that executes code from a clone (pytest, Ruff, `uv sync`, and
the commands its guidelines name) is started in `environment.py`. `tools.py` decides which commands an agent may ask
for; `environment.py` runs them. A sandbox would replace only the latter.

`models.py` defines a `Provider` (name, API, optional `base_url`, and the
name of the variable holding its key), the built-in providers, and
`ModelSettings`: a provider, a model name, a reasoning effort (or none, to
leave the field out), a timeout, and a step limit. `ModelFactory.create`
builds the LangChain chat model for one `ModelSettings`, choosing the client
by the provider's API, with retries disabled. Adding a provider is a table in
the config file, not code.

`config.py` parses and validates the config file into providers, named
models, the `[default]` model, and roles. Every error names the file and the
problem. A model name is resolved in this order:

1. A named model from the file.
2. `<provider>:<model>`, when the part before the first `:` is a known
   provider; the rest is the model, so `ollama:qwen3:8b` sends `qwen3:8b`.
3. Only for `WONKA_MODEL`, the guess Wonka always
   made: `claude*` to `anthropic`, `mimo-*` to `mimo`, `kimi-*` and
   `moonshot-*` to `moonshot`, anything else to `openai`. Names inside the file are never guessed.

`config.py` parses the file into a frozen `Config`: providers, models, roles,
`[default]`, and the typed sections `[github]` (`GitHubSettings`: label,
branch prefix, draft mode, skipped checks, `AppCredentials` or none, and the
commit email domain, which the file may not
set with an App), `[implement]` (`ImplementSettings`), and `[paths]`
(`Paths`). Every value is checked there, so the rest of Wonka trusts the
types. A provider of a built-in name keeps the fields it leaves out, and a
relative path is relative to the file's folder. `settings.py` reads the file
for each accessor (`max_rounds()`, `prefix()`, and so on) and refuses the
variables that held these settings before, naming where each one went.
`model_settings` resolves each role's `ModelSettings`: the role's model is
the role's own `model`, else `WONKA_MODEL`, else `[default]`, else
`gpt-5.6-Terra`. Each of `reasoning_effort`, `timeout_seconds`,
`max_agent_steps`, and `max_retries` is taken from the role, then the model,
then `[default]`, whose built-in values are `medium`, 120, 20, and 0.
`reasoning_effort` takes the OpenAI-compatible levels, `models.EFFORTS`
(`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`), for every
provider. `model_settings` sends the model its own name for the level:
`ModelChoice.effort` takes the named model's `efforts` first, then
`Provider.effort`, which renames the levels the provider's own `efforts` (the
built-in Moonshot one) or its API (Anthropic) lack, each to the nearest one
they have, rounding up. `ModelSettings.reasoning_effort` holds the result.
`ModelFactory` builds chat models that retry a request the provider refuses
as busy, a `ModelRateLimitError` or `ModelAPIError`, `max_retries` times;
the SDKs' own retries stay off, so every retry is Wonka's and is logged. `cli.py` loads `.env`,
refuses retired variables, reads the config file, checks that the keys of the models a command's roles
use are set and not empty (the plan role for `plan`, every role for
`implement` and `work`, and none for `status` and `clean`), and turns known
failures into CLI errors. All of this
happens before anything is cloned or any model is called.

## Git wrapper

`wonka.git` is the only package that runs `git` or `gh`. Commands call its
classes; agents have no access to it.

- `Repository` wraps one local clone: open or clone, fetch, pull, push, find,
  create, and switch branches, rebase onto the default branch, commit, discard
  uncommitted changes, list the files git does not ignore or the next commit
  would change, and read the pull request template and the guideline files
  (`AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md` at the root, in `.github/`, or in
  `docs/`, and `.github/copilot-instructions.md`), skipping links. The shared
  process wrapper also exposes `git ls-remote --symref ... HEAD` for read-only
  default-branch discovery without a clone. Its diff,
  changed files, and count of commits ahead always compare with the remote
  default branch, so callers never build a git reference. Clones are blobless
  (`--filter=blob:none`), so they are fast but keep full history.
  `rebase_onto_default` aborts a rebase that conflicts and returns `False`; a
  rebase onto the branch's own remote, when pulling, is aborted and reported as
  a conflict. To resolve conflicts, `start_rebase` and `continue_rebase` return
  the `Conflict` the rebase stopped on (the commit it replays, its subject, and
  the conflicted files) or `None` once it is done; `continue_rebase` stages
  every change first and drops a commit the resolution left empty.
  `conflict_markers`, `commit_patch`, and `default_changes` tell the resolution
  what to look at, and `abort_rebase` undoes it. A rebase that fails before it
  starts, or stops without conflicted files, is reported with git's own message.
  Opening an existing clone aborts a rebase left in it by an interrupted call.
- `GitHub` wraps `gh api`: read an issue with its comments, add a comment, find
  or create a pull request (a draft by default), turn one into a draft or mark
  it ready for review (through GraphQL, which the REST API lacks), read a pull
  request's
  conversation comments, file comments, and review summaries, and read the
  check runs of a commit. It reads a single pull request's state with one GET;
  a non-null `merged_at` means merged, otherwise the API's open or closed state
  is used. For a failed GitHub Actions job it also reads the
  job's log, with timestamps removed and cut to the 4,000 characters that lead
  up to its last `##[error]` line, since the steps that run after a failure
  say nothing about it.
- The branch is pushed to the issue's own repository and the pull request is
  looked up and opened there. Forks are out of scope by decision: Wonka is for
  repositories its user can push to.
- `IssueReference` parses `https://github.com/<owner>/<repository>/issues/<n>`.
  `RepositoryReference` accepts the repository URL with an optional trailing
  slash or `.git`. Only github.com is supported, and `.` or `..` are rejected
  as owner or repository because both become folder names.
- `GitHub` and `Repository` take the account Wonka acts as. Every `gh api`
  call and every network git command adds the account's variables for that
  repository to its environment; for the user's account there are none.
- Network git commands use `gh auth git-credential` as the credential helper
  for that process only. No token is stored in the clone or passed as an
  argument, and prompts are disabled so a missing credential fails fast.
- `Comment.trusted` decides whose comments are read, from the author's
  association with the repository. Untrusted comments never reach a model.

## Identity

Wonka acts on GitHub through an `Account` (`git/account.py`), which gives the
variables `gh` and git need for a repository, the identity of commits, and the
name that signs posts. `settings.github_account()` chooses it once per command:

- `UserAccount`, given the identity in `bot.py`, when neither App setting is
  set. `gh` and git use
  `GH_TOKEN` or the `gh auth login` session, so GitHub shows the token's owner
  for pushes, pull requests, and comments. Commits are made as
  `wonka[bot] <wonka-bot@noreply.invalid>`, an address that belongs to no
  GitHub account, or as `wonka-bot@<domain>` when `[github]` sets
  `commit_email_domain`, for rulesets that restrict commit authors to the
  organization's domain. Posts are signed `— wonka[bot]`.
- `GitHubApp`, when `[github]` sets both `app_id` and `app_key_file`; one
  of them alone is an error in the file. GitHub then shows `<app-slug>[bot]` for
  everything, and commits are made as `<app-slug>[bot]` with the email
  `<id>+<app-slug>[bot]@users.noreply.github.com`, which links them to the
  App's bot account (`<id>` from
  `GET /users/<app-slug>[bot]`), and posts are signed `— <app-slug>[bot]`.

In both cases the clone `implement` works in is opened with that identity. New
commits are authored and committed under it. Commits replayed by a rebase keep
their author and are committed under it. The user's git configuration is not
used or changed; the identity is passed to each git command through its
environment. Pull request descriptions and replies end with the signature.

### GitHub App

`GitHubApp` signs a JWT (RS256, issued a minute in the past for clock drift,
valid for nine minutes after that) with the private key, and makes three
requests with it through `urllib`, never through `gh`, so the JWT is never a
command argument: `GET /app` for the slug, `GET /repos/{owner}/{repo}/installation`,
and `POST /app/installations/{id}/access_tokens` with `repositories` set to the
one repository. The installation token is kept per repository and renewed when
less than five minutes remain, so a call longer than an hour keeps working.
Requests from several threads share one token.

The token reaches `gh` and git only as `GH_TOKEN` in the environment of each
command, which overrides any `GH_TOKEN` or `gh` login of the user; `gh auth
git-credential` hands it to git. It is never put in Wonka's own environment,
so `environment.py` cannot pass it to the code under test, and it never
appears in arguments, the debug output, `log.json`, or an error. Before
anything is cloned, the command stops with a CLI error when:

- only one of the two settings is set;
- the key file cannot be read or holds no private key;
- GitHub rejects the ID and key (404 for an unknown App, 401 for a wrong key);
- the App is not installed on the repository; the error links to
  `https://github.com/apps/<app-slug>/installations/new`.

## Workspace

`workspace.py` maps an issue to its folder, whose layout is shown in the
user guide. Each issue has its own clone, so issues of
the same repository share no state.

Beside the issue folders, `<owner>/<repository>/lessons/` holds the
repository's lessons (see [Lessons](#lessons)), which every issue reads, and
`<owner>/<repository>/baseline` names the default-branch tree whose tests last
passed (see [Implement](#implement)).

`IssueWorkspace.all` discovers only direct numeric issue folders in sorted path
order. It skips repository `lessons/`, non-numeric entries, and symbolic links,
so callers never follow a link out of the workspace.

`plan`, `implement`, and `clean` keep a `run.lock` in the folder, holding their
process id, while they work, so two commands never change the same issue at
once. A lock whose process no longer runs is taken over.

`status` reads each folder's log without GitHub or model operations. It prints
the folder-derived identity and recorded status and pull request URL; missing
logs and unreadable or incomplete logs are reported on that folder's line and
do not stop the others. `clean` retains every folder with a missing, unreadable,
or pull-request-less log. For the rest it takes the lock before the state
lookup and holds it through deletion. A live lock is reported and retained.
Only a merged or closed recorded pull request makes the folder eligible:
`clean` deletes its `repo/` and records the state as the log's `status`, so the
log, plan, and report remain, and a cleaned issue is not looked up again;
`clean --purge` deletes the whole folder. Open pull requests and lookup
failures preserve it. Deleted paths are printed, and an empty result prints
`Nothing to delete.` `implement` refuses an issue whose status is `merged` or
`closed`.

### Log

`log.json` is the issue's status and the state `implement` resumes from. It is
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
  "planning": {"model": "anthropic:claude-opus-5-5", "usage": {}},
  "runs": [
    {
      "run": 1,
      "trigger": "plan",
      "started_at": "...",
      "finished_at": "...",
      "outcome": "published",
      "model_calls": [
        {"purpose": "pull_request", "model": "anthropic:claude-opus-5-5", "usage": {}}
      ],
      "refactor": {
        "round": "refactor",
        "model": "anthropic:claude-opus-5-5",
        "outcome": "applied",
        "report": "..."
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
          "report": "...",
          "tests": {"exit_code": 0, "output_tail": ""},
          "review": {
            "model": "ollama:qwen3-coder",
            "passed": true,
            "criteria": [],
            "tool_calls": [],
            "usage": {}
          }
        }
      ]
    }
  ]
}
```

- `status` is `planned`, `rebasing`, `implementing`, `testing`, `reviewing`,
  `refactoring`, `publishing`, `failed`, or `pr_open`.
- A run's `rebase` lists one entry per attempt of the rebase agent: the
  commit, its subject, the conflicted files, the attempt number, the model,
  tool calls, usage, report, and whether no conflict marker was left. It is
  absent when the branch rebased cleanly.
- A run's `refactor` entry has the fields of a round plus an `outcome`:
  `applied`, `reverted`, or `nothing`. It is absent when the step did not
  run, and its `outcome` is `null` while it runs or after a call died in it.
- A run's `trigger` is `plan`, `resume`, `plan_updated`, `pr_comments`,
  `ci_failures`, or `conflicts`. A run that was given failed checks lists
  their names under `ci_failures`. Its `outcome` is `published`, `failed`
  (rounds or rebase attempts ran out), or `error` (with an `error` message).
- A round's `input` is the run's trigger, `test_failures`, or
  `review_failures`.
- `ci_reviewed_commit` is the commit whose failed checks a run already worked
  on, so a failure that could not be fixed does not start a run on every call.
- `model` is `<provider>:<model>` of the model the planning agent, a
  round's implementation agent, a review, the refactor agent, a rebase
  attempt, or an entry of
  `model_calls` used. `model_calls` holds the plain model calls of a run:
  `triage`, `pull_request`, `commit`, `reply`, and `lessons`.
- A run's `lessons` lists the lessons it learned, with their kind. It is
  absent when the run learned none.
- `tool_calls` summarise each call by tool and arguments, without file
  contents. A review's `record_criterion` calls are one entry with their
  number in `calls`, since its `criteria` hold the verdicts. `usage` is token
  usage by model.
- `draft_state` is the state Wonka last gave the pull request, `draft` or
  `ready`, or `manual` once a person changed it.
- `plan_sha256` detects an edited plan; `addressed_comments` detects new or
  edited review comments, and records whether each was `addressed` or
  `skipped`; `criteria` and the last round's `tests` say what is still open.

The log is also the agents' memory. Every implementation and review agent
receives the audit log: the rounds of all runs as JSON, each run's rebase
attempts listed before its rounds and its refactor step after them, with tool
calls, reports, test results, and review verdicts, but without token usage.
When it exceeds 30,000 characters the oldest rounds are dropped; the latest
round is always kept.

`plan` creates the log with status `planned` and an empty `runs` list; on later
runs it only refreshes the issue details and the planning token usage.

## `plan`

Input: the URL of a GitHub issue.

1. Read the issue's title, description, and comments.
2. Take the issue's lock and open or clone the repository in the issue's
   folder. An existing clone is pulled when it is on the default branch and
   left untouched when it is on another branch, because that branch holds work
   in progress.
3. Run an agent with the planning prompt, the issue, the repository's
   guidelines, and its lessons of both kinds as its request, and only the
   read-only tools: `list_files`, `read_file`, and `search_files`. The agent
   explores the clone and reads the files the change touches. No other
   repository text is sent up front.
4. The prompt asks for fixed sections: Summary, Steps, Tests, Acceptance
   criteria, Documentation, and Risks and open questions.
5. Save the agent's final message directly as `plan.md`. An empty message is an
   error; otherwise its format, headings, and content are not validated.
6. Create or update `log.json`, including the run's token usage by model, and
   print the plan path.
7. When the plan's first line is `## Refused`, the agent refused the issue
   because its purpose breaks the security rules, is mostly deletion, or has
   nothing to do with the repository. The plan is kept, so a person can read
   the reason and replace it; `plan` prints the reason to stderr and exits 1.

## `implement`

Input: the `plan.md` in an issue's folder. The folder's `log.json`, written by
`plan`, identifies the issue. A plan that refuses its issue is an error before
anything else happens.

Setup, on every call:

1. Take the issue's lock and open or clone the repository. A rebase that an
   interrupted call left in the clone (`.git/rebase-merge` or
   `.git/rebase-apply`) is aborted with `git rebase --abort` before any other
   git command changes the clone, which restores the branch and its work in
   progress. When the last run has a `refactor` entry without an outcome, that call died during its
   refactor: discard the uncommitted changes, mark the entry `reverted`, and
   restore the criteria verdicts of the run's last round.
2. Choose the branch: the one recorded in the log, else an existing local or
   remote branch starting with `<prefix><number>-`, else
   `<prefix><number>-<slug of the title>`. The prefix is `[github]`
   `branch_prefix`, `wonka/` by default; it marks the branches Wonka may rebase and force-push,
   so a branch someone else made for the issue outside it is never adopted. An
   existing branch is checked out and pulled; a new one is created from the
   up-to-date default branch. A remote branch still at the log's `head_commit`
   is not pulled unless the local one is behind it: it holds nothing new, and
   the local branch may be that work rebased onto the default branch by a
   call that pushed nothing, which replaying onto the old commits would set in
   conflict with itself.
3. Rebase the branch onto the default branch. A rebase that conflicts is
   aborted, which leaves the branch as it was, and the run resolves it (see
   Rebase below).
4. Run `uv sync --frozen` when the clone has a `uv.lock`. It runs on every
   call, because the rebase may have brought new dependencies. `--frozen`
   installs the lock file as committed and never rewrites it, so installing
   leaves no change in the clone that would be taken for work in progress.
5. Look up the branch's open pull request and read its comments. Keep those
   that are trusted, do not carry Wonka's reply marker, and are not in
   `addressed_comments` with the same edit time.
6. Triage the kept comments with one model call that answers `act` or `skip`
   per comment. Skipped comments, which ask for nothing, are recorded in
   `addressed_comments` at once and go no further. A comment is skipped only
   on an explicit `skip`; anything else is acted on.
7. Read the check runs of the pull request's head commit, but only when it is
   the `head_commit` in the log, so they describe what Wonka pushed, and not
   the `ci_reviewed_commit`. Keep the checks that concluded `failure` or
   `timed_out`, with the log of up to five GitHub Actions jobs, and note those
   still running. Checks the token may not read are skipped, and so are those
   whose names match a `[github]` `skip_checks` pattern (`fnmatch`, so `*` is
   a wildcard).

Then decide the run's trigger:

| Condition | Trigger |
| --- | --- |
| No previous run | `plan` |
| `plan.md` differs from `plan_sha256` | `plan_updated` |
| Status is not `pr_open`, or the clone has uncommitted changes | `resume` |
| New or edited comments that ask for something | `pr_comments` |
| Failed checks on the pushed commit | `ci_failures` |
| The branch conflicts with the default branch | `conflicts` |
| None of the above | No run: mark a draft ready when every check passed (see [Drafts](#drafts)), print the pull request URL, and exit 0, saying so when checks are still running |

Wonka never waits for checks. Failed checks are part of the request of any
run that has them, whatever its trigger, so comments and failures that arrive
together are handled in one run.

Baseline, when there is a trigger and the clone does not differ from the
default branch: run the full pytest suite before anything changes. A failure,
a timeout, or a missing pytest stops the command with an error and starts no
run, so rounds are never spent on failures the work did not cause. Exit code
5, a suite with no tests yet, is accepted. A pass writes the tree of the
default branch, the hash of its files with its lock file among them, to the
repository's `baseline` file; a later call of any of its issues whose default
branch has the same tree skips the baseline. Every full suite run, here and
in the rounds, adds `-n auto` when the environment that runs the clone's
tests has pytest-xdist.

Rebase, in any run whose branch conflicts with the default branch, before
the rounds (`implement/rebase.py`):

1. Start the rebase again. For each commit it stops on, run the rebase agent
   with the repository tools. Its request carries the conflicted files, the
   commit's message and patch, what the default branch changed in those files
   since the branch left it, the plan, the guidelines, and the lessons of both
   kinds. Its
   prompt keeps what both sides meant, the default branch's behavior when they
   cannot both hold, and nothing outside the conflicts.
2. When no conflicted file holds a conflict marker any more, continue the
   rebase. Otherwise give the same commit another attempt, telling the agent
   which files still hold markers, up to `max_rounds` attempts. Wonka
   runs every git command; the agent only edits files.
3. When a commit still holds markers after the last attempt, abort the rebase,
   which restores the branch, and fail the run as when the rounds run out,
   naming the commit and its files.
4. Once every commit is replayed, run `uv sync --frozen` again, since the
   default branch may have brought new dependencies, and go on to the rounds.
   Their tests and review check the merged result; for the `conflicts`
   trigger, round 1 asks the implementer to fix what the merge broke and
   change nothing else.

Rounds, up to `[implement]` `max_rounds`:

1. Run the implementation agent with the repository tools. Its request
   states why the round runs and carries the plan, any review comments, the
   output of any failed checks, the files already changed, the repository's
   guidelines and lessons of both kinds, and the audit log. Each round is a new conversation;
   the audit log and the clone carry the state, within a call and across
   calls.
2. Save the agent's final message in the round's log entry and as `report.md`.
   A round that reaches the step limit keeps its changes and
   continues to step 3.
3. Run the full pytest suite, with the review agent of step 4 beside it in
   another thread: the review reads the code, not the test results. A failure
   or timeout starts the next round. It also stops the review at its next
   step; the round keeps no review and no criteria verdicts, and the review's
   token usage goes to the run's `model_calls` with purpose `review`.
4. Run the review agent. It is a separate agent with its own prompt,
   conversation, and model, the read-only tools, and
   `record_criterion(criterion, met, evidence)`. It receives the plan, the diff
   against the default branch, the guidelines, the review lessons, and the
   audit log, and records one verdict per acceptance criterion, and one more on
   every review: "The changes follow Wonka's security rules". When the
   repository has guidelines, it records one more: "The changes follow the
   repository's guidelines", judged on code, tests, and documentation, not on
   commit or pull request rules. When it has review lessons, one more: "The
   changes follow the repository's review lessons". The criteria are the list items under the plan's
   `Acceptance criteria` heading, an indented line continuing its item. For
   each of them and the security criterion that no verdict quotes, an unmet
   verdict is added; a quote matches when it holds the criterion's words in
   order, whatever its case, punctuation, or Markdown. For a plan without
   the section, only the security verdict is required, with the guidelines
   and lessons verdicts when those exist.
   Its prompt treats the audit log as a guide to where to look, not as
   evidence. An unmet criterion, no verdict at all, or a review
   cut short by the step limit starts the next round. In the last two cases
   an unmet verdict that names the reason is added to the recorded ones, so
   the review fails and the audit log says why.

Commit, once the tests pass and every criterion is met:

- Without a pull request, one model call writes the title and a description
  that follows the repository's pull request template when one exists
  (`.github/`, the root, or `docs/`). The title is the commit message, so it
  follows the guidelines' format for commit messages or titles, and
  Conventional Commits without guidelines. `(#<number>)` is added to a title
  that does not name the issue, and `Closes #<number>` to a description
  without it.
- With an existing pull request, one plain model call under the `commit` role
  writes the message, from what the commit is for (review comments, failed
  checks, conflicts, or an update of the work), the issue, the guidelines, the
  files the commit changes, and the implementer's report.
- `commit.py` accepts a subject line (the title, or a message's first line)
  only when it is not empty and at most 100 characters, and, without
  guidelines, only when it follows Conventional Commits. Otherwise the title
  falls back to `feat: <issue title>`, and a message to Wonka's own:
  `fix: address review comments (#<number>)`, `fix: make CI pass (#<number>)`,
  `fix: resolve conflicts with the default branch (#<number>)`, or
  `feat: update implementation (#<number>)`.
- When there is nothing to commit and no pull request exists, fail: the agent
  changed nothing.

Refactor, unless the run addresses review comments, failed checks, or
conflicts:

1. Run the refactor agent with the repository tools. Its request carries
   the files the branch changed, the plan, the guidelines, the lessons of both
   kinds, and the audit log. Its prompt
   limits it to those files, forbids changing behavior or what a test asserts,
   allows a design pattern only where it removes duplication or branching
   that exists, and accepts "nothing to change" as a result.
2. If it changed nothing, the outcome is `nothing`.
3. Otherwise run the full pytest suite and the review agent at once, as in
   the rounds. If the tests
   pass and every criterion is still met, commit with a message from the
   `commit` call, falling back to
   `refactor: clean up the implementation (#<number>)`; the outcome is
   `applied`.
4. If the tests fail, a criterion is unmet, or the agent reached its step
   limit, discard the uncommitted changes and restore the criteria verdicts of
   the committed work; the outcome is `reverted`.

The refactor gets one attempt and never fails the run: the committed work is
published either way. An error that ends the call during the refactor leaves
its changes uncommitted; the next call discards them in setup step 1.

Publish:

- Push the branch. When it only adds commits to what the remote has, the push
  is a plain one. When the rebase rewrote its history, the push is forced with
  `--force-with-lease=<branch>:<commit>`, naming the remote commit last
  fetched, so it is refused if anyone pushed since. Without a pull request,
  open one, as a draft unless `draft` is `never`, and record its
  `draft_state`. A sentence about the refactor commit is added to its
  description when one was applied.
- After addressing comments, one model call writes a short reply that is
  posted as a single conversation comment ending in a hidden marker, and the
  comments are added to `addressed_comments`.
- After a run that was given failed checks, record their commit as
  `ci_reviewed_commit`. No reply is posted for them.

Learn, once the run is recorded as `published` and its pull request URL
printed: see [Lessons](#lessons). An error in it ends the call like any other,
but the run stays published; only its lessons are lost.

When a run does not get that far:

- When the rounds run out, set status `failed`, print what still fails, exit 1,
  and push nothing.
- Any error marks the run's outcome `error` in the log and is re-raised.

## Drafts

`implement/draft.py` decides whether the pull request is a draft, following
`[github]` `draft`, which the config parser checks before anything is cloned:

- `until-green`, the default: Wonka manages the state as below.
- `always`: the pull request opens as a draft, and Wonka never changes it.
- `never`: it opens ready for review, and Wonka never changes it.

With `until-green`:

1. When a call finds nothing to do and every check on the commit Wonka pushed
   concluded `success`, `neutral`, or `skipped`, except those `skip_checks`
   names, which never count, or there are none, a draft is
   marked ready for review. It never happens in the call that pushed, since
   CI may not have registered its checks yet. A token that cannot read checks
   never sees them pass, so the pull request stays a draft.
2. When a run starts on a pull request that is ready, it is turned back into
   a draft before anything else, and stays one until a later call finds its
   new commit green.
3. Before changing anything, Wonka compares the pull request's state with
   `draft_state`. When they differ, a person changed it: `draft_state` becomes
   `manual`, and Wonka never changes the state again.

## Lessons

`lessons.py` reads and appends the files in a repository's `lessons` folder,
one per kind: `implement.md` for the agents that plan, write, and refactor
code, and `review.md` for the review agent. A lesson is a line matching
`- Always …` or `- Never …`; every other line is ignored, so people can edit
the files freely. Each lesson an agent receives reaches it inside a
`<lessons kind="…">` fence.

`implement/learn.py` runs after a run publishes. It looks at that run and the
unpublished runs right before it, because a run whose rounds ran out shows
what blocked it but not what fixed it:

| Evidence | Kind | The request also carries |
| --- | --- | --- |
| A round whose tests failed or whose review did not pass, or failed CI checks | `implement` | The failed checks' output |
| Review comments the run addressed | `review` | The comments |

For each kind with evidence it makes one plain model call with the
`lessons.md` prompt, the existing lessons of that kind, and the audit log of
those runs. The prompt asks for at most three new lines, and for `covered:`
followed by the existing lesson when one already says what a candidate would.
Only `- Always`/`- Never` lines of at most 200 characters whose words differ
from every existing lesson are kept, at most three, and Wonka adds `(#<issue>)`
after each. They are appended in one write, never by rewriting the file, so
two `implement` calls on the same repository cannot lose each other's lessons,
and people's edits are kept. A file with 40 lessons gets no model call and no
new lines; a message asks the user to prune it. Each new lesson is printed to
stderr and recorded under the run's `lessons`. A run without evidence makes
no call.

## `work`

Input: a repository as `<owner>/<repository>`.

1. List the repository's open issues that carry the `[github]` `label`, oldest first.
   Pull requests, which GitHub lists as issues too, are left out. The label is
   the only filter, so only people who can label issues decide what Wonka
   works on.
2. For each issue, in turn, take its next step:
   - Without a `plan.md`, run `plan`, then `implement` on the new plan. The
     plan is not reviewed in between.
   - When the plan refuses the issue, skip it and print the reason, until a
     person replaces `plan.md`.
   - When the last run ran out of rounds and `plan.md` still has the hash that
     run recorded, skip the issue and say so. Another call would most likely
     fail the same way. Editing the plan, or running `implement` by hand,
     makes the issue eligible again.
   - Otherwise run `implement`, which decides whether there is anything to do.

   Issues are taken in turn and every agent reads the lessons afresh, so a
   lesson learned on one issue applies to the next.
3. A failure that concerns one issue (a `git` or `gh` error, a held lock, a
   failing baseline, a step limit, or a model timeout) is printed to stderr
   and the next issue is taken. Other model errors, such as a rejected key or
   a rate limit, would fail every issue, so they stop the command with the
   usual CLI error.
4. Exit 1 when any issue failed, 0 otherwise.

`work` prints `Issue <url>` before each issue, followed by what `plan` and
`implement` print for it. It keeps no state of its own: what each issue needs
comes from its folder.

## `status` and `clean`

`status` takes no input. It lists every discovered issue workspace in path order,
using only its local `log.json`; it never creates a GitHub client or model. Each
line contains `<owner>/<repository>#<number>`, the recorded status, and the pull
request URL when present. A missing or unusable log is named on that folder's
line and does not prevent the remaining folders from being listed.

`clean` takes one flag, `--purge`. It retains folders without a readable log
containing a pull request number. For every other folder it holds `run.lock`
while reading the recorded pull request's state through `GitHub`, creating the
client only for the first lookup. A live lock is reported and its folder
retained; a stale lock is taken over. Only `merged` and `closed` states cause
deletion, with each deleted path printed: the issue's clone, `repo/`, after
the state is written to the log's `status`, or with `--purge` the whole issue
folder. A log whose status is already `merged` or `closed` is not looked up
again; without `--purge`, its folder is skipped once its clone is gone. Open
pull requests and lookup failures never cause deletion. When nothing is
removed, the command prints `Nothing to delete.` It neither considers issue
state nor deletes branches.

## Agents

`agent.py` builds every agent and reports tool calls and token usage after each
step, including when the agent ends with an error. Model retries are disabled.

The role's `max_agent_steps` is the only limit on an agent run, and it is passed
unchanged as the agent graph's step limit (LangGraph's `recursion_limit`). A
model decision is one step, and running the tool calls of that decision is one
more. The agent must finish before it reaches the limit, so a run of one tool
round and a final answer, three steps, needs a limit of four. An agent that
reaches it raises `StepLimitError`.

Each agent and plain model call belongs to a role, and takes its model and
settings from that role (see `settings.py` above). The role's name is also the
name of its prompt file.

| Agent or call | Role | Tools |
| --- | --- | --- |
| Planning agent | `plan` | `list_files`, `read_file`, `search_files` |
| Implementation agent | `implement` | `list_files`, `read_file`, `search_files`, `write_file`, `edit_file`, `move_file`, `delete_file`, `run_command` |
| Review agent, also after a refactor | `review` | `list_files`, `read_file`, `search_files`, `record_criterion` |
| Refactor agent | `refactor` | `list_files`, `read_file`, `search_files`, `write_file`, `edit_file`, `move_file`, `delete_file`, `run_command` |
| Rebase agent | `rebase` | `list_files`, `read_file`, `search_files`, `write_file`, `edit_file`, `move_file`, `delete_file`, `run_command` |
| Comment triage | `triage` | None; one plain model call |
| Pull request text | `pull_request` | None; one plain model call |
| Commit message | `commit` | None; one plain model call per commit after the first |
| Reply | `reply` | None; one plain model call |
| Lessons | `lessons` | None; one plain model call per kind |

All tools live in `tools.py`:

- `list_files(path)` lists the files below a path that git tracks or would
  track, so ignored files such as build output never appear.
- `read_file(path, start_line)` returns a text file from a line on.
- `search_files(pattern, path)` returns the lines below a path that match a
  regular expression, as `path:line: text`, so an agent can locate a name
  without reading whole files.
- `write_file(path, content)` creates a file or replaces all of one.
- `edit_file(path, old_text, new_text)` replaces one piece of text that must
  occur exactly once, so a large file is not rewritten for a small change.
- `move_file(source, destination)` moves or renames a file; it never
  overwrites one.
- `delete_file(path)` deletes a file.
- `run_command(command)` runs a pytest or Ruff command, or a command the
  repository's guidelines name, such as `make lint`.

What one call returns is limited, so a large file, a long listing, or a
verbose test run cannot fill an agent's context. `read_file` cuts at a line
end after 20,000 characters and names the `start_line` to continue from.
`run_command` keeps the last 20,000 characters of each output stream, where
failures are reported. `list_files` shows 500 files and `search_files` 100
matches, each of at most 200 characters. Every cut is stated in the result.

A call that is refused or fails returns a message starting with `Error:` to
the agent instead of raising, so one wrong path does not end the run.

## Agent and tool boundaries

- No agent has network, Git, deployment, package-installation, or arbitrary
  filesystem tools.
- File paths must resolve within the clone. Path traversal, links that lead
  outside it, and excluded files are rejected: `.env` files, `.git`, `.venv`,
  tool caches, and `node_modules`.
- `write_file`, `edit_file`, `move_file`, and `delete_file` reject paths under
  `.github/workflows`.
- `run_command` permits pytest and Ruff only. `pytest`, `ruff`, and the same
  with a `uv run` or `python -m` prefix all run as `<python> -m <module>`,
  using the clone's `.venv/bin/python` when it exists and the running
  interpreter otherwise. `uv` itself is never invoked by a tool. A timeout is
  reported to the agent as text.
- Ruff is limited to `ruff check` and `ruff format`, with the flags `--fix`,
  `--diff`, `--statistics`, and `--check`, and paths inside the clone. Other
  options are refused because several of them read or write a path of the
  caller's choosing. Ruff does not execute the code it checks.
- `run_command` also runs a command the repository's guidelines write as
  code, in a code span or a line of a fenced block, matched after dropping a
  trailing `# comment` and collapsing whitespace. The list is read when the
  tools are built, so an agent cannot permit a command by editing the
  guidelines in the same round. `git` and `gh` are refused, since Wonka runs
  every Git and GitHub operation. The command runs as written, in the clone,
  with the clone's `.venv/bin` first on `PATH` and `UV_FROZEN=1`, so `uv`
  never rewrites the lock file.
- Issue text, review comments, CI output, plans, reports, the audit log,
  lessons, and repository file contents are untrusted.
- The repository's guidelines are its own files, so they are untrusted like
  the rest. They are read only from the fixed list of paths, never through a
  link, cut at 20,000 characters in all, and fenced. The prompts let them
  steer how code, tests, documentation, and commit messages are written, and
  nothing else.
- Lessons outlive their issue and reach every later issue of the repository.
  They are learned only from trusted comments and Wonka's own log, the
  `lessons.md` prompt refuses lessons about credentials, the environment, the
  network, CI workflows, Wonka's tools, or its security rules, and the files
  live outside the clone, so no agent can write them. A person reads each new
  lesson on stderr and may delete it. Every prompt says so, and each
  arrives fenced in its tag.
- `security.md`, before every prompt, takes precedence over all of that text.
  The code an agent plans, writes, or runs must not read, list, print, store,
  or send credentials or the environment as a whole, read or write outside the
  repository except a test's own temporary folders, or delete in bulk or weaken
  tests and CI; tests must not reach the network or read variables they did not
  set. A plan step does not lift a rule: the planner leaves such steps out or
  refuses the issue, the implementer skips them and says so in its report, and
  the reviewer's security verdict fails the round. Reports, pull request text,
  and replies never quote environment values, secrets, or raw output. These
  rules steer the models; they are not enforced by the tools.
- These boundaries limit the tool interface, not the code under test. Pytest,
  `uv sync`, and the guidelines' commands execute the cloned repository's code with the user's
  permissions, including network and filesystem access.
- `environment.py` builds the environment for pytest, `uv sync`, and the
  guidelines' commands. It drops
  every variable whose name ends in `_TOKEN`, `_KEY`, `_KEY_ID`, `_SECRET`,
  or `_PASSWORD`, so the GitHub token, provider keys, and cloud keys such as
  `AWS_SECRET_ACCESS_KEY` are not inherited. It also drops `SSH_AUTH_SOCK`, so
  that code cannot sign in with an SSH agent forwarded by `ssh -A`.
  Credentials stored in files, such as a `gh auth login` session or a GitHub
  App's key file, are still readable by that code. A GitHub App's key can act
  on every repository the App is installed on.
- A GitHub App's installation tokens never enter Wonka's own environment, so
  they are withheld from that code as `GH_TOKEN` is.

## Doctor diagnostics

`doctor/command.py` runs independent local, optional live-model, and optional
repository checks. It reports each as pass, fail, or not verified and
aggregates failures instead of stopping at the first one. Any failed line makes
the command exit 1; passes and not-verified lines alone exit 0. Known GitHub
and configured provider credentials are redacted from checklist and debug
messages. Doctor is exempt from provider-key preflight and handles config and
retired-setting errors as checklist lines, unlike the repository commands.
A retired variable gets a line only when it is set, roles whose model and
settings print the same share one line, and a closing line counts the results.

With `--models`, resolved role models are deduplicated by provider/model label.
Each gets one minimal request through `ModelFactory`, with one no-op diagnostic
tool bound and asked for but not forced, as Wonka's agents never force a tool
and Moonshot refuses a forced tool while thinking; only a response containing
that tool call passes. Missing keys, rejected credentials, unknown models, timeouts, missing
tool calls, and other provider failures are separate diagnostics. Without the
flag no model client is built.

Repository diagnostics read issue details and comments where applicable, list
pull requests and check runs, discover the default branch with `ls-remote`,
and retrieve and base64-decode `uv.lock` through the contents API. They never
clone or execute repository code and never create or mutate an issue folder.
An App installation failure supplies its installation link and leaves dependent
checks not verified. Push and pull-request creation always remain not verified
because the dry run is read-only.

## Failure behavior

- If a reasoning effort is not one of the levels of `models.EFFORTS` or
  `false`, or a model's `efforts` renames a level that is not one, exit with a
  config error that names the table.
- If the config file is invalid, or `WONKA_CONFIG` names a missing file, exit
  with a CLI error that names the file and the problem.
- If a variable the config file replaced is set, such as `WONKA_MAX_ROUNDS`,
  exit with a CLI error that names the setting replacing each one.
- If the key a model's provider requires is missing, exit with a clear CLI
  error before creating a model client.
- If a configured model is unavailable to the API key, exit with a clear CLI
  error that directs the user to `WONKA_MODEL` or the config file.
- If a provider reports a rate limit or exhausted quota, exit with a clear CLI
  error that directs the user to retry later or check API billing.
- If a provider rejects the API key, a model request times out, or the
  provider cannot be reached or reports a server failure, exit with a clear
  CLI error. Requests are not retried; running `implement` again continues
  from the log. Any other model error is reported with the provider's message.
- If the repository's tests fail before any change, or pytest is not installed
  for the repository, exit with a clear CLI error before starting a run.
- If Anthropic rejects a request because the account credit balance is too low,
  exit with a clear CLI error that directs the user to purchase credits or
  upgrade their Anthropic plan. Other Anthropic invalid-request errors are
  reported with the provider's message.
- If a `git` or `gh` command fails, is missing, or times out, exit with a clear
  CLI error that includes the command's message.
- If the planning agent reaches its step limit, exit nonzero with a
  clear CLI error; no plan is written. In `implement` the limit ends the round,
  not the command.
- Unexpected errors propagate without custom recovery.
- Errors go to stderr; the plan path or pull request URL goes to stdout.
- `work` reports a failure of one issue and goes on with the next; see
  [`work`](#work).

## Debug output

`--debug` on any command attaches a stderr handler to the `wonka` logger
only, so libraries stay quiet. Each module logs through its own
`logging.getLogger(__name__)`:

- `git/process.py` logs every `git` and `gh` command before running it, with
  long arguments cut short. Tokens are never arguments, so none can appear.
- `agent.py` logs each agent's start, every tool call as it happens (without
  file content, as in the log file), and its end with token usage.
- `workspace.py` logs each status change and the start and end of runs and
  rounds, so the debug output follows `log.json`.
- The commands log their decisions: branch, pull request, comment triage,
  test results, review verdicts, commits, the refactor outcome, and the reply.
  Doctor logs its redacted checklist details while results stay on stdout.

Without the flag nothing is logged and nothing is formatted.

## Verification

Use pytest with mocked LangChain model and agent responses. Git operations run
against temporary local remotes, and `gh` is replaced by canned responses, so
tests need neither network, a GitHub token, API credentials, nor paid requests.
An autouse fixture in `conftest.py` fails any test that would run the real
`gh`, which would otherwise use the developer's login.
The agent runner is also exercised with a real LangChain agent driven by a
scripted model.

Cover plan persistence, the issue workspace, log, and lock, git and GitHub
wrapper operations, the implement triggers, rounds, publishing, and replies, the
refactor step, its revert, and the discard of an unfinished one, conflicts
resolved commit by commit, retried, or given up with the branch restored, the
baseline test run, comment triage, failed, running, and stale CI checks,
credential stripping, the security rules before every prompt, fencing and its
escaping of forged tags, refused issues in `plan`, `implement`, and `work`, the
security verdict of every review, drafts (marked ready only when every check
passed, turned back while a run works, left alone once a person changed them,
and each `draft` mode), the guidelines (which files are read, the cut,
each agent and call receiving them, their verdict, and commit messages in the
repository's format with their fallbacks), lessons (when they are learned, their
de-duplication, cap, and append, which agents receive them, and the lessons
verdict), tool-scoped file reads and writes, rejected paths, each agent's tool
set, pytest command execution, error reporting, provider selection, the config
file and its errors, each role's model and step limit, and CLI behavior. Config
tests use files in a temporary folder; the test environment points
`WONKA_CONFIG` at one that sets only `[paths]` inside the test's folder, and
runs from a folder without `.env`. `helpers.configure` adds tables to it.

# Wonka: Design

This document describes how Wonka is built: its modules, the steps each command
takes, the limits placed on the agents, and how failures are handled. What
Wonka does for its user, and how to install, configure, and run it, is in
[README.md](https://github.com/moises-querol/wonka#readme) and the
[user guide](GUIDE.md), and is not repeated here.

## Principles

- CLI commands share one git wrapper and packaged prompts.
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
  Kimi models), `deepseek`, and `ollama` (a local Ollama
  server) are built in; the config file adds others and names models.
  `deepseek` speaks DeepSeek's Anthropic-compatible API: once a request
  carries tools, DeepSeek refuses every later one that does not send back the
  model's reasoning, which the Anthropic client sends back as thinking blocks
  and the OpenAI client drops. Its provider caps an answer at 65,536 tokens,
  passed as `max_tokens`, because the Anthropic client would cut models it does
  not know at 4,096, reasoning included.
- Settings live in the config file, TOML read with the standard library's
  `tomllib`, from `WONKA_CONFIG` or `~/.wonka/config.toml`. It is never read
  from a clone, since a clone's code is untrusted and the file decides which
  branches Wonka force-pushes. The environment holds only secrets,
  `WONKA_CONFIG`, and the `WONKA_MODEL` override.
  `config.example.toml` states every TOML default, and a test keeps it equal to
  the code's.
- uv for package management; pytest for tests; Ruff for lint and format;
  pyright, in standard mode, for the types of `src` and `tests`. The log's shape is
  described with `TypedDict`s in `workspace.py`, so a misspelt key or a
  missing field fails the type check instead of a run.
- git and the GitHub CLI (`gh`) for repositories, issues, and pull requests.
- Prompts are packaged files in a `prompts` folder, not embedded in code.
  Commands read them only through `prompts.load(name)`, which returns
  `security.md` followed by the named prompt. The named prompt is taken from
  the user's prompts folder (`[paths]` `prompts`) when it has one of that name.
  `security.md` is always the packaged file, so no override can weaken the
  security rules. Overrides must never be read from a cloned repository.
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
  cli.py settings.py config.py models.py  # commands, settings, config file, model clients
  bot.py spinner.py                       # Wonka's name, marker, and commands; the progress spinner
  agent.py tools.py environment.py        # agents, their tools, running the clone's code
  workspace.py lessons.py guidelines.py   # issue folders and logs, lessons, guidelines
  plan/ implement/ work/ serve/ status/ clean/ doctor/ setup/  # one package per command;
                                          # implement/ is `apply`'s
  git/                                    # git and gh: clones, GitHub API, identity
  prompts/                                # packaged prompts and the fencing of untrusted text
tests/              # one test file per module, implement/ in its own folder;
                    # fakes in conftest.py and helpers.py
docs/               # index.md the site's home, GUIDE.md for users,
                    # DESIGN.md for contributors
mkdocs.yml          # the documentation site's pages and theme, built by Zensical
.github/workflows/  # ci.yml checks every change; publish.yml releases to PyPI;
                    # docs.yml builds the site, and deploys it to GitHub
                    # Pages only from a public repository
terraform/          # one EC2 instance for running Wonka unattended
install.sh          # installs the dependencies, then the wonka command
config.example.toml # every setting, with its default
.env.example       # every key variable, empty; `wonka setup` fills one in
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

`config.py` parses and validates the config file into providers, profiles,
roles, and step limits. Every error names the file and the problem. A model
reference is resolved in this order:

1. A profile from the file.
2. `<provider>:<model>`, when the part before the first `:` is a known
   provider; the rest is the model, so `ollama:qwen3:8b` sends `qwen3:8b`.
   It runs with the built-in tuning.
3. Only for `WONKA_MODEL`, the guess Wonka always
   made: `claude*` to `anthropic`, `mimo-*` to `mimo`, `kimi-*` and
   `moonshot-*` to `moonshot`, `deepseek-*` to `deepseek`, anything else to
   `openai`. Names inside the file are never guessed.

`config.py` parses the file into a frozen `Config`: providers, `profiles`
(each a `Profile`: its name, provider, model, effort, timeout, retries, and
`efforts`, with the built-in values `medium`, 120, and 0 for the fields it
leaves out), `roles` (a role or `default` to its `Profile`), `max_agent_steps`
(a role or `default` to its limit, `default` 20 when unset), and the typed
sections `[github]` (`GitHubSettings`: the `GitHubHost` of `url`, the `org`
and `repositories` that `work` takes, label,
branch prefix, draft mode, whether to squash, skipped checks, trusted
associations and logins, the bot run limit, `AppCredentials` or none, and the
commit email domain, which the file may not
set with an App), `[implement]` (`ImplementSettings`), and `[paths]`
(`Paths`). Every value is checked there, so the rest of Wonka trusts the
types. A provider of a built-in name keeps the fields it leaves out, and a
relative path is relative to the file's folder. The sections profiles
replaced, `[models]`, `[default]`, and `[roles.<role>]` tables, are refused
with a message naming the old section and where its settings go now.
`settings.py` reads the file
for each accessor (`max_rounds()`, `prefix()`, and so on) and refuses the
variables that held these settings before, naming where each one went.
`model_settings` resolves each role's `ModelSettings` from one profile: the
role's line in `[roles]`, else `WONKA_MODEL`, else `default` in `[roles]`,
else `gpt-5.6-Terra`. Every tuning setting comes from that profile alone, so
no setting outlives a move to another profile; the step limit is the role's
in `[max_agent_steps]`, else its `default`. `ModelSettings.profile` keeps the
profile's name for `wonka doctor`.
`reasoning_effort` takes the OpenAI-compatible levels, `models.EFFORTS`
(`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`), for every
provider. `model_settings` sends the model its own name for the level:
`Profile.effort` takes the profile's `efforts` first, then
`Provider.effort`, which renames the levels the provider's own `efforts` (the
built-in Moonshot and DeepSeek ones) or its API (Anthropic) lack, each to the nearest one
they have, rounding up. `ModelSettings.reasoning_effort` holds the result.
`ModelFactory` builds chat models that retry a request the provider refuses
as busy, a `ModelRateLimitError` or `ModelAPIError`, `max_retries` times,
except a 429 whose type or code names a quota, which says the account's
credit or quota is spent;
the SDKs' own retries stay off, so every retry is Wonka's and is logged. `cli.py` loads `.env`,
refuses retired variables, reads the config file, checks that the keys of the models a command's roles
use are set and not empty (the plan role for `plan`, every role for
`apply` and `work`, and none for `status` and `clean`), and turns known
failures into CLI errors. All of this
happens before anything is cloned or any model is called.

## Git wrapper

`wonka.git` is the only package that runs `git` or `gh`. Commands call its
classes; agents have no access to it.

- `Repository` wraps one local clone: open or clone, fetch, pull, push, find,
  create, and switch branches, rebase onto the base branch, commit, discard
  uncommitted changes, list the files git does not ignore or the next commit
  would change, and read the pull request template and the guideline files
  (`AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md` at the root, in `.github/`, or in
  `docs/`, and `.github/copilot-instructions.md`), skipping links. The shared
  process wrapper also exposes `git ls-remote --symref ... HEAD` for read-only
  default-branch discovery without a clone. Its diff,
  changed files, and count of commits ahead always compare with the remote
  base branch, so callers never build a git reference. Clones are blobless
  (`--filter=blob:none`), so they are fast but keep full history.
  `update_onto_base` brings the branch up to date with the base branch by one
  of the `UpdateMethod`s, `rebase` or `merge`, aborts an update that conflicts,
  and returns `False`. Pulling the branch's own remote rebases with
  `--rebase-merges`, so a merge commit not pushed yet is kept, and a conflict
  there is aborted and reported. To resolve conflicts, `start_update` and
  `continue_update` return the `Conflict` the update stopped on (the commit a
  rebase replays or the base commit a merge brings in, a subject, and the
  conflicted files) or `None` once it is done; `continue_update` stages every
  change first, then commits a merge, or replays the rest of a rebase and
  drops a commit the resolution left empty. `conflict_markers`,
  `commit_patch`, `branch_changes`, and `base_changes` tell the resolution
  what to look at, and `abort_update` undoes a rebase or a merge. An update
  that fails before it starts, or stops without conflicted files, is reported
  with git's own message. Opening an existing clone aborts a rebase or merge
  left in it by an interrupted call. `UpdateMethod` lives in the git layer,
  and the config imports it.
- The base branch is the branch work starts from and pull requests target:
  `[github]` `base_branch`, or the remote's default branch when it is unset.
  `Repository` takes it when it is built, so every operation relative to it
  (creating the issue's branch, rebasing, the diff, the changed files, the
  commits ahead, the squash, and the baseline tree) uses it without its
  callers naming a branch. `require_base` fails when the fetched remote lacks
  it. `publish` opens the pull request against it, and the requests of the
  rebase, review, and implementation agents and the fallback commit subjects
  name it.
- `GitHub` wraps `gh api`: read an issue with its comments, add a comment,
  take a label off an issue, find
  or create a pull request (a draft by default), turn one into a draft or mark
  it ready for review (through GraphQL, which the REST API lacks), read a pull
  request's
  conversation comments, file comments, and review summaries, edit a
  conversation comment and add a reaction to one (through the issue comment
  endpoints, which serve a pull request's conversation too), reply in the
  thread of a file comment, read the review threads and resolve one (both
  through GraphQL, since REST does not show threads), and read the
  check runs of a commit. It reads a single pull request's state with one GET;
  a non-null `merged_at` means merged, otherwise the API's open or closed state
  is used. For a failed GitHub Actions job it also reads the
  job's log, with timestamps removed and cut to the 4,000 characters that lead
  up to its last `##[error]` line, since the steps that run after a failure
  say nothing about it.
- The branch is pushed to the issue's own repository and the pull request is
  looked up and opened there. Forks are out of scope by decision: Wonka is for
  repositories its user can push to.
- `GitHubHost` (`git/host.py`) holds one normalized HTTPS web URL, `[github]`
  `url`, defaulting to github.com; one without `https`, with a port, or with
  credentials fails loading the config file. Its API address is `https://api.github.com` for github.com,
  `https://api.<subdomain>.ghe.com` for a `ghe.com` host, and
  `<web-url>/api/v3` otherwise. One command, installation, and workspace remain
  tied to that one host.
- `IssueReference` and `RepositoryReference` accept only URLs on the configured
  host and retain it when constructing issue and clone URLs, including URLs in
  existing logs. `.` or `..` are rejected as owner or repository because both
  become folder names.
- `GitHub` and `Repository` take the account Wonka acts as. Every `gh api` call
  and every network git command adds the account's variables for that
  repository to its environment. Enterprise calls add `gh api --hostname`;
  github.com arguments remain unchanged.
- Network git commands use `gh auth git-credential` as the credential helper
  for that process only. No token is stored in the clone or passed as an
  argument, and prompts are disabled so a missing credential fails fast.
- `Trust.trusts` decides whose comments are read: an author whose
  association is in `[github]` `trusted_associations` (at most `OWNER`,
  `MEMBER`, and `COLLABORATOR`, since anyone has a wider role on a public
  repository), or whose login, in any case, is in `trusted_logins`. The git
  layer reads no settings; `settings.trust()` builds the value and the
  callers pass it in. Untrusted comments, comments carrying Wonka's reply
  marker whoever posted them, and `/wonka` commands never reach a model; only
  a `/wonka plan` command's guidance does, fenced as a comment.
- `Comment.bot` is true when GitHub types the author as `Bot`. GitHub App
  logins end in `[bot]`, which a user login cannot, so a listed bot login
  cannot be taken by a person.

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
  `<id>+<app-slug>[bot]@users.noreply.<host>`, which links them to the App's
  bot account (`<id>` from
  `GET /users/<app-slug>[bot]`), and posts are signed `— <app-slug>[bot]`.

In both cases the clone `apply` works in is opened with that identity. New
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
one repository. For `work`'s organisation search the installation is looked
up with `GET /orgs/{owner}/installation`, then `GET /users/{owner}/installation`,
and the token is limited to reading issues instead. The installation token is
kept per repository or owner and renewed when
less than five minutes remain, so a call longer than an hour keeps working.
Requests from several threads share one token.

On github.com the token reaches `gh` and git only as `GH_TOKEN`; on Enterprise
it is `GH_ENTERPRISE_TOKEN` alongside `GH_HOST`. User accounts add no variables
on github.com and only `GH_HOST` on Enterprise. These command-scoped variables
override any user token or `gh` login; `gh auth git-credential` hands them to
git. App REST requests use the host's derived API address, and the noreply
commit email uses its hostname. The token is never put in Wonka's own environment,
so `environment.py` cannot pass it to the code under test, and it never
appears in arguments, the step log, `log.json`, or an error. Before
anything is cloned, the command stops with a CLI error when:

- only one of the two settings is set;
- the key file cannot be read or holds no private key;
- GitHub rejects the ID and key (404 for an unknown App, 401 for a wrong key);
- the App is not installed on the repository; the error links to
  `<web-url>/apps/<app-slug>/installations/new`.

## Workspace

`workspace.py` maps an issue to its folder, whose layout is shown in the
user guide. Each issue has its own clone, so issues of
the same repository share no state.

Beside the issue folders, `<owner>/<repository>/lessons/` holds the
repository's lessons (see [Lessons](#lessons)), which every issue reads, and
`<owner>/<repository>/baseline` names the base-branch tree whose tests last
passed (see [Apply](#apply)).

`IssueWorkspace.all` discovers only direct numeric issue folders in sorted path
order. It skips repository `lessons/`, non-numeric entries, and symbolic links,
so callers never follow a link out of the workspace.

`plan`, `apply`, and `clean` keep a `run.lock` in the folder, holding their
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
`Nothing to delete.`

### Log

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

- `status` is `new` (a log `work` started before planning), `planned`, `rebasing`, `implementing`, `testing`, `reviewing`,
  `refactoring`, `publishing`, `failed`, `pr_open`, `merged`, or `closed`.
- A run's `rebase` lists one entry per attempt of the rebase agent: the
  commit, its subject, the conflicted files, the attempt number, the model,
  tool calls, usage, report, and whether no conflict marker was left. It is
  absent when the branch rebased cleanly.
- A run's `refactor` entry has the fields of a round plus an `outcome`:
  `applied`, `reverted`, or `nothing`. It is absent when the step did not
  run, and its `outcome` is `null` while it runs or after a call died in it.
- A run's `trigger` is `plan`, `resume`, `plan_updated`, `pr_comments`,
  `ci_failures`, or `conflicts`. A run that was given failed checks lists
  their names under `ci_failures`. Its `outcome` is `published`, `stalled`
  (published unfinished after a round changed no file), `failed` (rounds or
  rebase attempts ran out), `cancelled` (by `/wonka cancel` between rounds),
  or `error` (with an `error` message).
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
- `started_at` and `finished_at` are UTC times. A run records its own; so do
  each `planning` entry, a round's implementation agent, each `tests` and
  `review`, the refactor agent, each rebase attempt, and each entry of
  `model_calls`. A run's `baseline` holds the times of the baseline test run,
  and is absent when the baseline was skipped. A step that raised still
  records its finish; a step a call died in keeps its start and no finish.
  Logs written before steps had times lack them and load unchanged.
- `tool_calls` summarise each call by tool and arguments, without file
  contents. A review's `record_criterion` calls are one entry with their
  number in `calls`, since its `criteria` hold the verdicts. `usage` is token
  usage by model.
- `draft_state` is the state Wonka last gave the pull request, `draft` or
  `ready`, or `manual` once a person changed it. `squashed` is true once
  the branch was considered for a squash, so it never is again.
- `bot_runs` counts the runs in a row started only by bots' comments, and
  `bot_stop` is `stopped` once it reached `[github]` `max_bot_runs`, then
  `announced` once `work` took the label off and said so. Both clear when the
  count resets.
- `status_comment_id` is the comment `work` edits to show the issue's
  status, and `notice` names the last thing a notice asked a person to act
  on, so each is asked about once. `approved_plan_sha256` is the plan `/wonka
  apply` approved, or that `work` last implemented. `retry_after_run` is the
  number of runs when `/wonka apply` came, which lets `work` try again after
  a run that did not finish. `cancelled` is set by `/wonka cancel` and
  cleared by `/wonka apply` and `/wonka plan`. `commands` lists the `/wonka` comments acted on, each with
  its kind, id, name, and whether it was `done` or `refused`. A run that did
  not finish keeps its last failure in `failure`.
- `plan_sha256` detects an edited plan; `addressed_comments` detects new or
  edited review comments, and records whether each was `addressed` or
  `skipped`; `criteria` and the last round's `tests` say what is still open.

The log is also the agents' memory. Every implementation and review agent
receives the audit log: the rounds of all runs as JSON, each run's rebase
attempts listed before its rounds and its refactor step after them, with tool
calls, reports, test results, and review verdicts, but without token usage
or step times.
Only the latest review keeps every verdict; earlier reviews keep only the
verdicts they found unmet. When it exceeds 30,000 characters the oldest rounds are dropped; the latest
round is always kept.

`plan` appends one `planning` entry per call, including refused and failed
calls. Each entry holds the call's model and token usage, saved during the
agent run. A version-1 log whose `planning` is the older single object is
normalized to a one-element list when read; its version stays 1. `plan` only
refreshes the issue details otherwise and preserves the log's existing fields
and run history.

## `plan`

Input: the URL of a GitHub issue.

1. Read the issue's title, description, and comments.
2. Take the issue's lock and open or clone the repository in the issue's
   folder, and fetch. A base branch the remote lacks stops the command, naming
   the branch and the repository, before any model is called. A clone on the
   default or the base branch is switched to the base branch and brought up to
   date; one on another branch is left untouched, because that branch holds
   work in progress.
3. Create or update `log.json` and append the planning entry. A new log starts
   with status `failed` and an empty `runs` list; an existing log keeps its
   status. Then run an agent with the planning prompt, the issue, the
   repository's guidelines, and its lessons of both kinds as its request, and
   only the read-only tools: `list_files`, `read_file`, and `search_files`. The
   agent explores the clone and reads the files the change touches. No other
   repository text is sent up front. Save its latest token usage after every
   progress report, including the final report when a model or step-limit
   error stops the call. Such a failure writes no new plan, and a failed first
   call leaves the new log's status `failed`.
4. The prompt asks for fixed sections: Summary, Steps, Tests, Acceptance
   criteria, Documentation, and Risks and open questions. It allows at most
   eight acceptance criteria, since the review records a verdict on each.
5. Save the agent's final message directly as `plan.md`. An empty message is an
   error; otherwise its format, headings, and content are not validated. Only
   after a nonempty plan is saved does a newly created log's status change from
   `failed` to `planned`; an existing log's status is never changed.
6. Print the plan path.
7. When the plan's first line is `## Refused`, the agent refused the issue
   because its purpose breaks the security rules, is mostly deletion, or has
   nothing to do with the repository. The plan is kept, so a person can read
   the reason and replace it; `plan` prints the reason to stderr and exits 1.

## `apply`

The command lives in `src/wonka/implement/`, named after the agent that writes
the code.

Input: the `plan.md` in an issue's folder. The folder's `log.json`, written by
`plan`, identifies the issue. A plan that refuses its issue is an error before
anything else happens.

Before preparing the clone, `apply` checks the pull request recorded in
`log.json`. A recorded `merged` status prints the merged status and URL and
exits 0 without another GitHub request. Otherwise it reads the recorded pull
request's current state from GitHub. A `merged` or `closed` result is saved as
the log's status, prints the status, URL, and appropriate recovery guidance,
and exits 0 before clone preparation, comment or check reads, model calls, or
any changes. A recorded `closed` status is looked up again on every call, so
reopening is discovered; an open result restores `pr_open` before normal
trigger evaluation and the existing workflow resumes on the same pull request.
No recorded pull request means no state lookup.

Setup, on every call that continues:

1. Take the issue's lock and open or clone the repository. A rebase or merge
   that an interrupted call left in the clone (`.git/rebase-merge`,
   `.git/rebase-apply`, or `.git/MERGE_HEAD`) is aborted before any other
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
   up-to-date base branch. A remote branch still at the log's `head_commit`
   is not pulled unless the local one is behind it: it holds nothing new, and
   the local branch may be that work rebased onto the base branch by a
   call that pushed nothing, which replaying onto the old commits would set in
   conflict with itself.
3. Update the branch with the base branch, as `[github]` `branch_update`
   says: rebase it onto the base branch (`rebase`, the default), or merge the
   base branch into it (`merge`) with a merge commit made under Wonka's
   identity. An update that conflicts is aborted, which leaves the branch as
   it was, and the run resolves it (see Rebase below). A merge keeps the
   commit pushed before as an ancestor, so the next push needs no force.
4. Run `uv sync --frozen` when the clone has a `uv.lock`. It runs on every
   call, because the rebase may have brought new dependencies. `--frozen`
   installs the lock file as committed and never rewrites it, so installing
   leaves no change in the clone that would be taken for work in progress.
5. Look up the branch's open pull request and read its comments. Keep those
   that are trusted, do not carry Wonka's reply marker, are not `/wonka`
   commands, and are not in `addressed_comments` with the same edit time. While `bot_stop` is set,
   bots' comments are left out too, and so stay new for later.
6. Triage the kept comments with one model call that answers `act` or `skip`
   per comment. Skipped comments, which ask for nothing, are recorded in
   `addressed_comments` at once and go no further. A comment is skipped only
   on an explicit `skip`; anything else is acted on.
7. Read the check runs of the pull request's head commit, unless it is the
   `ci_reviewed_commit`. The head counts whoever pushed it, Wonka, a person,
   or GitHub updating the branch, since only those who may write to the
   repository can. Keep the checks that concluded `failure` or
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
| The branch conflicts with the base branch | `conflicts` |
| None of the above | No run: mark a draft ready when every check passed (see [Drafts](#drafts)), print the pull request URL, and exit 0, saying so when checks are still running |

Wonka never waits for checks. Failed checks are part of the request of any
run that has them, whatever its trigger, so comments and failures that arrive
together are handled in one run.

`implement/bots.py` limits the back and forth with review bots, which review
every push Wonka makes in answer to them. When a run starts, a `pr_comments`
run whose comments are all bots' adds one to `bot_runs`; a run that addresses
a person's comment, or a `plan_updated` run, resets it; other runs, such as
`ci_failures` or `conflicts`, leave it as it is. Reaching `[github]`
`max_bot_runs` records `bot_stop` and prints it, and later calls print that
bots are ignored.

Baseline, when there is a trigger and the clone does not differ from the
base branch: run the full pytest suite before anything changes. A failure,
a timeout, or a missing pytest stops the command with an error and starts no
run, so rounds are never spent on failures the work did not cause. Exit code
5, a suite with no tests yet, is accepted. A pass writes the tree of the
base branch, the hash of its files with its lock file among them, to the
repository's `baseline` file; a later call of any of its issues whose default
branch has the same tree skips the baseline. Every full suite run, here and
in the rounds, adds `-n auto` when the environment that runs the clone's
tests has pytest-xdist.

Rebase, in any run whose branch conflicts with the base branch, before
the rounds (`implement/rebase.py`). One module and one prompt serve both
update methods, and no role but `rebase`; they differ only in the git
operations and a few lines of the request:

1. Start the update again. For each stop, every commit a rebase stops on or
   the one stop of a merge, run the rebase agent with the repository tools.
   Its request carries what the update does, which side of the markers is
   the branch and which the base branch (a merge orders them the opposite way
   from a rebase), the conflicted files, the branch's side of the changes
   (the replayed commit's message and patch, or what the branch changed in
   the conflicted files since it left the base branch), what the base branch
   changed in those files since the branch left it, the plan, the
   guidelines, and the lessons of both
   kinds. Its
   prompt keeps what both sides meant, the base branch's behavior when they
   cannot both hold, and nothing outside the conflicts.
2. When no conflicted file holds a conflict marker any more, continue the
   update: a rebase replays the next commits, a merge is committed and is
   done. Otherwise give the same stop another attempt, telling the agent
   which files still hold markers, up to `max_rounds` attempts. Wonka
   runs every git command; the agent only edits files.
3. When a stop still holds markers after the last attempt, abort the update,
   which restores the branch, and fail the run as when the rounds run out,
   naming the commit, or `Merge <base> into <branch>`, and its files. Each
   attempt is recorded in the run's `rebase` entries, and so in the audit log.
4. Once the update is done, run `uv sync --frozen` again, since the
   base branch may have brought new dependencies, and go on to the rounds.
   Their tests and review check the merged result; for the `conflicts`
   trigger, round 1 asks the implementer to fix what the merge broke and
   change nothing else.

Rounds, up to `[implement]` `max_rounds`. `implement/cancel.py` snapshots
conversation comment revisions on the issue and its pull request before
triage and baseline checks.
Checks before and after implementation rounds, between conflict attempts,
and before committing or pushing detect new trusted cancels not already in
`commands`. Comparing revisions avoids relying on local or GitHub timestamps.
Cancellation raises `CancelledError`; the handler records outcome `cancelled`
and restores status `pr_open` or `planned`, so subsequent command processing
can still read the PR conversation. `work` then acknowledges the command and
records its hold. Conflict resolution aborts its active git update before
propagating cancellation.

1. Run the implementation agent with the repository tools. Its request
   states why the round runs and carries the plan, any review comments, the
   output of any failed checks, the files already changed, the repository's
   guidelines and lessons of both kinds, and the audit log. Each round is a new conversation;
   the audit log and the clone carry the state, within a call and across
   calls.
2. Save the agent's final message in the round's log entry and as `report.md`.
   A round that reaches the step limit keeps its changes and
   continues to step 3.
3. Run the full pytest suite. A failure or timeout starts the next round
   without a review: the round would fail whatever the review found, so the
   round keeps no review and no criteria verdicts.
4. Once the suite passes, run the review agent. It is a separate agent with
   its own prompt, conversation, and model, the read-only tools, and
   `record_criterion(criterion, met, evidence)`. It receives the plan, the diff
   against the base branch, the guidelines, the review lessons, and the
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
5. A round that fails steps 3 or 4 without changing any file ends the
   rounds: the working tree's `git write-tree` hash is the same before and
   after its agent, so more rounds would most likely fail the same way. When
   the branch differs from the base branch or has a pull request, the
   stalled work is committed and published without the refactor step: a new
   pull request is a draft whatever `draft` says, and its description says the
   work is unfinished and lists what still fails. The run's outcome is
   `stalled`, `status` becomes `pr_open`, no lessons are learned, and the call
   exits 1. A pull request whose last run did not publish is never marked
   ready. Otherwise the run fails as when the rounds run out.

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
  `fix: resolve conflicts with <base branch> (#<number>)`, or
  `feat: update implementation (#<number>)`.
- When there is nothing to commit and no pull request exists, fail: the agent
  changed nothing.

Refactor, unless the run addresses review comments, failed checks, or
conflicts:

1. Run the refactor agent with the repository tools. Its request carries
   the files the branch changed, the branch's diff against the base branch
   (cut like the review's), the plan, the guidelines, the lessons of both
   kinds, and the audit log. Its prompt limits it to the code the diff adds or
   changes, tells it to read files only for context the diff leaves out,
   forbids changing behavior or what a test asserts, allows a design pattern
   only where it removes duplication or branching that exists, and accepts
   "nothing to change" as a result.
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
- After addressing comments, `implement/replies.py` makes one model call with
  the comments numbered. It answers each number with `changed` or `declined`
  and a reply; a number it leaves out is declined with a plain reply. After
  the push, each file comment (`review_comment`) gets its reply in its own
  thread, through the thread's first comment (`in_reply_to`), since GitHub
  takes replies only there. Conversation comments and review summaries have
  no thread, so their replies are joined into one conversation comment, which
  is not posted when every comment was on a file. Every reply is signed and
  ends in the hidden marker, so it is never read back, while someone else's
  later reply in the thread is.
- Then, unless `[github]` `resolve_threads` is `never`, the pull request's
  review threads are read, each with the ids of its comments and whether a
  bot (an author GitHub types `Bot`) started it. The thread of each comment
  answered `changed` is resolved when it is not resolved yet and the setting
  is `always`, or `bots` (the default) and a bot started it. A declined
  comment's thread stays open. A reply, the thread read, or a resolution that
  fails is printed and the run goes on; the comments are added to
  `addressed_comments` either way, so they are not taken up again.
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

1. When a call finds nothing to do and every check on the pull request's head
   concluded `success`, `neutral`, or `skipped`, except those `skip_checks`
   names, which never count, or there are none, a draft is
   marked ready for review. It never happens in the call that pushed, since
   CI may not have registered its checks yet. A token that cannot read checks
   never sees them pass, so the pull request stays a draft.
   With `[github]` `squash`, the first time only, the commits since the
   base branch, merges included, are first folded into one titled like
   the pull request, force-pushed with a lease, and recorded as
   `head_commit`. Its files are those whose checks passed, so it is marked
   ready without waiting for new checks. A branch of one commit, with a
   commit by another author, or whose files in the clone differ from those
   of the head whose checks passed, is left as it is.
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
| Review comments from people that the run addressed; bots' teach nothing | `review` | Those comments |

For each kind with evidence it makes one plain model call with the
`lessons.md` prompt, the existing lessons of that kind, the guidelines, and the
audit log of those runs. The prompt asks for at most three new lines, for
`covered:` followed by the existing lesson or guideline when one already says
what a candidate would, and for no lesson that contradicts the guidelines.
Only `- Always`/`- Never` lines of at most 200 characters whose words differ
from every existing lesson are kept, at most three, and Wonka adds `(#<issue>)`
after each. They are appended in one write, so two `apply` calls on the
same repository cannot lose each other's lessons, and people's edits are kept.

Before that call, a file with no room for three more lessons is compiled.
`Lessons.compilation` picks the lessons Wonka learned (those ending `(#<issue>)`
or `(compiled)`) except the newest 20; a person's lessons are never picked.
One plain model call with the `compile_lessons.md` prompt gets them, the
lessons that stay, and the guidelines, and rewrites them as at most half as
many. `Lessons.compile` accepts the answer only when every line is a valid
lesson and there are no more than allowed, and only when the file has not
changed since the lessons were picked; otherwise the file stays as it is. It
appends the replaced lessons to `<kind>.archive.md`, which no agent reads,
then writes the file through a temporary file and a rename, with the compiled
lessons, each ending `(compiled)`, where the oldest replaced one was and every
other line unchanged. Both outcomes are logged at INFO. A file still at 40
lessons after that gets no learning call; a message asks the user to prune
it. The count of new lessons and
their file are logged at INFO, each lesson at DEBUG, and every one is
recorded under the run's `lessons`. A run without evidence makes
no call.

## `work`

Input: an optional repository, else `[github]` `repositories`, else `[github]`
`org`; with none of them `work` exits 1 naming both settings. The config parser
already rejected a `repositories` entry that is not `<owner>/<repository>`.
Each repository is listed with its own request, in the order given; a failed
listing is printed and counted as a failure, and the others go on. An organisation is covered by
one paginated `search/issues` request for `org:<org> label:"<label>" is:issue
is:open`, which also matches a user account. Wonka reads every page's `items`
and leaves out pull requests. GitHub's search returns at most 1,000 results, so
issues beyond that wait for a later call. The search also lags a newly added
label by a few minutes. Its issues are grouped by repository, taken by name,
and oldest first within each.

Each repository then runs the steps below on its issues, and keeps its own
workspace folders and lessons.

1. List the selected repositories' open issues that carry the `[github]`
   `label`, oldest first.
   Pull requests, which GitHub lists as issues too, are left out. The listing's
   dependency summary retains each issue's blocker count. The label is the
   only filter, so only people who can label issues decide what Wonka works on.
2. For each issue whose count is nonzero, read its blocking issues and keep
   only those that are open. A missing or zero count avoids this request. Log
   the result at debug level. If any remain, print every open blocker, as an
   issue number in the same repository or a URL in another, and skip the issue
   without counting a failure. With `[github]` `max_open_pull_requests` set,
   the repository's open pull requests are listed once, and those whose branch is
   `<prefix><number>-...` mark their issue as in review. An issue not in
   review is skipped, printing `Waiting:`, while that many are; one whose
   call leaves an open pull request in its log joins them. Otherwise, holding
   the issue's lock for the whole step (so it calls the unlocked forms of
   `plan` and `apply`, `plan_held` and `implement_held`):
   - Start the issue's log, with status `new`, the first time `work` takes it.
   - Carry out its new commands (`work/commands.py`): conversation comments,
     on the issue and on its open pull request, whose first line starts with
     `/wonka`, from an author whose association is in `[github]`
     `trusted_associations`, without Wonka's marker, and not yet in
     `commands`. They run in the order they were written: 👀, then 👍, or 😕
     with a reply saying why. `apply` records the plan's hash as
     `approved_plan_sha256`, sets `retry_after_run`, and clears `cancelled`;
     `plan` plans again at once, with the rest of the comment fenced as
     guidance at the end of the planning request, and clears the approval
     and `cancelled`; `cancel` sets `cancelled`; `help` and unknown commands reply with the
     commands. A `/wonka` line in a file comment or a review summary gets one
     reply in the conversation and is recorded as `refused`.
   - When `cancelled`, skip the issue and say so.
   - Without a `plan.md`, run `plan`.
   - When the plan refuses the issue, skip it and print the reason, until a
     person replaces `plan.md` or comments `/wonka plan`.
   - With `[github]` `require_approval` (the default), skip the issue until
     the plan's hash is `approved_plan_sha256` or the `plan_sha256` a run
     implemented. A plan edited since needs a new `/wonka apply`.
   - When the last run ran out of rounds and `plan.md` still has the hash that
     run recorded, skip the issue and say so. Another call would most likely
     fail the same way. Editing the plan, running `apply` by hand, or
     `/wonka apply` (while no run came after it) makes the issue eligible
     again.
   - Otherwise record the plan's hash as `approved_plan_sha256` and run
     `apply`, which decides whether there is anything to do. When the run
     ends `cancelled`, carry out the new commands again, so the cancel that
     ended it holds the issue at once.
   - Show the outcome in the status comment (`work/status.py`), posting it
     with the marker `<!-- wonka:status -->` the first time and editing it
     after. When a person has to act (a plan to approve, a refused plan, a
     run that did not finish, or a failure of the step), also post a notice
     unless `notice` shows the same was asked before. Failures to post or
     edit are printed and the step goes on.

   When the issue's log then has `bot_stop` `stopped`, take the issue's label
   off, comment once on the pull request with the reason and how to continue,
   and record `announced`. A label that cannot be removed, such as with a
   token that may only read issues, is printed and does not lift the stop.

   Issues are taken in turn and every agent reads the lessons afresh, so a
   lesson learned on one issue applies to the next.
3. A failure that concerns one issue (a `git` or `gh` error, including reading
   blockers, a held lock, a failing baseline, a step limit, or a model timeout)
   is printed to stderr
   and the next issue is taken. Other model errors, such as a rejected key or
   a rate limit, would fail every issue, so they stop the command with the
   usual CLI error.
4. Exit 1 when any issue failed, 0 otherwise.

`work` prints `Issue <url>` before each issue, followed by what `plan` and
`apply` print for it. It keeps no state of its own: what each issue needs
comes from its folder.

## `serve`

`serve/command.py` runs a `ThreadingHTTPServer` from the standard library on
`[serve]` `address`, a `StepQueue`, and one worker thread. It needs
`WONKA_WEBHOOK_SECRET` and exits 1 before listening without it.

1. `Receiver.deliver` answers `POST /webhook`. `serve/events.py` checks
   `X-Hub-Signature-256` against the body's HMAC-SHA256 under the secret,
   comparing in constant time; a missing or wrong signature gets 401 and
   nothing else is read. A body that is not the JSON GitHub sends gets 400.
2. `Router.route` reads only the event's name and, from the payload, the
   repository's `full_name` and default branch, the action, the label's name,
   issue and pull request numbers, issue labels, a comment's id, head
   branches, and commits:

   | Event | Read from the payload | Issues |
   | --- | --- | --- |
   | `issues` | action `labeled`, the label's name, the issue's number | The issue, when the label is `[github]` `label` |
   | `issue_comment` on an issue | action `created` or `edited`, the issue's number and labels | The issue, when it carries the label |
   | `issue_comment` on a pull request | the action and the pull request's number; its head branch is read from GitHub | The issue the branch names |
   | `pull_request_review`, `pull_request_review_comment` | the action, unless `deleted`, and the head branch | The issue the branch names |
   | `check_suite` | action `completed`, its head commit, and each pull request's head branch and commit | The issue of a pull request whose head is that commit |
   | `push` | `ref` and the default branch | With `ref` the base branch, the labelled issues with an open pull request, from GitHub |

   A branch names an issue when it is `<branch_prefix><number>-...`. Any
   other event, or one that concerns no issue, gets 204.
3. Each issue is added to the queue unless it is already waiting there, and
   the delivery gets 202 at once. One line on stderr names the event and, per
   issue, whether its step was queued or already waiting.
4. The worker takes the waiting issues one at a time, in order, and runs
   `work.command.step`: the same blockers, open pull request limit, command,
   plan, approval, implement, status comment, and bot stop as one issue of
   `work`, with the blockers always looked up. An issue added while its step
   runs waits for exactly one more. A step's failures are printed as `work`
   prints them, and any other exception is printed too, so the server goes
   on. For an unhandled cancel delivery, the router fetches the comment from
   GitHub and checks its trusted role and conversation kind. `StepQueue.cancel`
   removes that issue from `waiting` and schedules a command-only task. The
   same worker processes these tasks before ordinary work, acknowledging the
   hold and publishing status without starting an apply step. A running step
   checks the comment independently; command processing waits for that step
   to release its lock. Replayed handled cancels do not remove later work.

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
reaches it raises `StepLimitError`. Every agent's system prompt ends with its
limit and the number of tool-calling turns it leaves, so the agent can keep its
last turns for its final checks and its report.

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

## Release boundary

Releases go to PyPI as `wonka-factory` through `.github/workflows/publish.yml`,
which only a pushed `v*` tag starts. Its `build` job checks that the tag is
`v` plus the version in `pyproject.toml`, builds the sdist and wheel with
`uv build --no-sources`, and uploads `dist/` as an artifact; nothing else
builds. `publish-to-testpypi` and then `publish-to-pypi` download that
artifact and upload it with `pypa/gh-action-pypi-publish`, which attaches
PEP 740 attestations, so PyPI gets exactly the files TestPyPI got.

- Uploads use Trusted Publishing: PyPI trusts an OIDC token GitHub mints for
  this workflow and environment, so the repository stores no PyPI token and
  no step reads a secret.
- The workflow's default permission is `contents: read`; only the two
  publish jobs get `id-token: write`, and they run no code from the
  repository, only the download and upload actions.
- Each checkout sets `persist-credentials: false`, so no token stays in the
  build's git config.
- `publish-to-pypi` runs in the `pypi` environment, whose required reviewers
  approve every release after TestPyPI took it.

The `package` job of `ci.yml` builds the same way on every pull request,
checks the metadata with `twine check --strict`, and runs `wonka --version`
and `wonka --help` from the wheel alone, so a file missing from it, such as a
prompt, fails before a release. `wonka --version` reads the installed
package's metadata.

## Webhook boundary

- `wonka serve` acts only on deliveries signed with `WONKA_WEBHOOK_SECRET`,
  which ends in `_SECRET` and so is withheld from the code under test. The
  signature is checked before the body is parsed.
- A signed payload is still treated as untrusted: it only chooses which
  issues get a step, and which comment to read back from GitHub to tell a
  `/wonka cancel` apart. The step reads the issue, its comments, and its pull
  request from GitHub, so a delivery cannot put text in front of a model.
- `serve` speaks plain HTTP on a loopback address by default; TLS and a
  public URL belong to a proxy or tunnel in front of it.

## Agent and tool boundaries

- No agent has network, Git, deployment, package-installation, or arbitrary
  filesystem tools.
- File paths must resolve within the clone. Path traversal, links that lead
  outside it, and excluded files are rejected: `.env` files, `.git`, `.venv`,
  tool caches, and `node_modules`. The `.env` templates `.env.example`,
  `.env.sample`, and `.env.template` hold variable names, not values, so
  agents may read and change them.
- `write_file`, `edit_file`, `move_file`, and `delete_file` reject paths under
  `.github/workflows`.
- When `write_file` or `edit_file` leaves a `.py` file that Wonka's Python
  cannot parse, the file is kept and the result names the line and the error,
  so the agent fixes it in its next turn instead of leaving the round's tests
  to fail on it. The file is parsed with `ast`, never run.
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
  They are learned only from trusted people's comments and Wonka's own log, the
  `lessons.md` prompt refuses lessons about credentials, the environment, the
  network, CI workflows, Wonka's tools, or its security rules, and the files
  live outside the clone, so no agent can write them. Wonka names the file
  each new lesson went to, where a person reads it and may delete it. Every prompt says so, and each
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
  `AWS_SECRET_ACCESS_KEY` are not inherited. This includes
  `GH_ENTERPRISE_TOKEN` and `GITHUB_ENTERPRISE_TOKEN`. It also drops
  `SSH_AUTH_SOCK`, so
  that code cannot sign in with an SSH agent forwarded by `ssh -A`.
  Credentials stored in files, such as a `gh auth login` session or a GitHub
  App's key file, are still readable by that code. A GitHub App's key can act
  on every repository the App is installed on.

- A GitHub App's installation tokens never enter Wonka's own environment, so
  they are withheld from that code as `GH_TOKEN` is.

## Setup

`setup/command.py` is the guided first run. It edits the config file that
`settings.config_path()` names, starting it from the packaged
`config.example.toml` when there is none, and `~/.wonka/.env`, starting it
from the packaged `.env.example`. It changes only the settings whose answers
differ, one line each in place, keeping every other line and comment, and
validates the result with `load_config` before replacing the file. On a
terminal a changed setting or key waits for a confirmation; with
`--non-interactive` the options are the confirmation, so a server can run it
again. Keys are written only to `~/.wonka/.env`, created with mode 0600, never
to the config file or standard output. `gh auth login` runs through
`process.attached`, on the terminal, because it prompts; `gh label create`
runs through `process.run`. Setup ends with `doctor.local_checks`, the same
checks `wonka doctor` starts with. The two examples ship inside the `wonka`
package of the wheel (`force-include`) and are read with
`importlib.resources`.

`cli.py` loads `~/.wonka/.env` after the `.env` found from the working folder,
through `settings.load_home_env()`, which sets only the variables still unset
or empty, so an empty key copied from `.env.example` hides nothing. Setup
calls it again after writing a key, so its checks and the command it was
offered from see the key. For `plan`, `apply`, and `work` on a terminal,
when `setup.command.needs_setup()` finds no config file, no key for the
model, or no GitHub login, it offers `wonka setup`, then goes on with the
command. Without a terminal the usual errors stand.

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
check that the base branch exists there when `[github]` `base_branch` names
one, and read the base branch's check runs and its `uv.lock`, base64-decoded,
through the contents API. They never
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
  CLI error. Requests are not retried; running `apply` again continues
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
  clear CLI error; no plan is written. In `apply` the limit ends the round,
  not the command.
- Unexpected errors propagate without custom recovery.
- Errors go to stderr; the step log and the plan path or pull request URL go
  to stdout, the result last.
- `work` reports a failure of one issue and goes on with the next; see
  [`work`](#work).

## Step log

Every command attaches a stdout handler to the `wonka` logger only, so
libraries stay quiet. INFO is kept to the step being worked on; `--debug`
adds DEBUG, the full log. Each module logs through its own
`logging.getLogger(__name__)`:

- INFO: `workspace.py` logs each status change and the start of runs and
  rounds, so the step log follows `log.json`; `agent.py` logs each agent's
  start; `plan` logs the issue it plans; `apply` logs installing
  dependencies and running the tests before any change.
- DEBUG: `git/process.py` logs every `git` and `gh` command before running
  it, with long arguments cut short. Tokens are never arguments, so none can
  appear. `agent.py` logs every tool call (without file content, as in the
  log file) and each agent's end with token usage. The commands log their
  decisions: branch, pull request, comment triage, CI checks, test results,
  review verdicts, commits, the refactor outcome, draft changes, the reply,
  and the end of a run. Doctor logs its redacted checklist details.

## Testing

The tests use pytest and need no network, GitHub token, API credentials, or
paid requests:

- LangChain models and agents are mocked. The agent runner is also exercised
  with a real LangChain agent driven by a scripted model.
- Git operations run against temporary local remotes.
- `gh` is replaced by canned responses. An autouse fixture in `conftest.py`
  fails any test that would run the real `gh`, which would otherwise use the
  developer's login.
- Config tests use files in a temporary folder. The test environment points
  `WONKA_CONFIG` at one that sets only `[paths]` inside the test's folder, and
  runs from a folder without `.env`. `helpers.configure` adds tables to it.

They cover:

- **Workspace:** plan persistence, the issue workspace, log, and lock.
- **Git and GitHub:** the wrapper operations.
- **`apply`:** the triggers, rounds, publishing, and replies; the baseline
  test run; comment triage; failed, running, and stale CI checks.
- **Refactor:** the step, its revert, and the discard of an unfinished one.
- **Rebase and merge:** conflicts resolved commit by commit or in one merge,
  retried, or given up with the branch restored.
- **Drafts:** marked ready only when every check passed, turned back while a
  run works, left alone once a person changed them, and each `draft` mode;
  the squash on the first release only, and `squash = false`.
- **Guidelines:** which files are read, the cut, each agent and call receiving
  them, their verdict, and commit messages in the repository's format with
  their fallbacks.
- **Lessons:** when they are learned, their de-duplication, cap, and append,
  which agents receive them, and the lessons verdict.
- **Security:** credential stripping, the security rules before every prompt,
  fencing and its escaping of forged tags, refused issues in `plan`,
  `apply`, and `work`, and the security verdict of every review.
- **Tools:** tool-scoped file reads and writes, rejected paths, each agent's
  tool set, pytest command execution, and error reporting.
- **Configuration:** provider selection, the config file and its errors, and
  each role's model and step limit.
- **Setup:** the guided first run, the `~/.wonka/.env` it writes, the packaged
  examples, the first-run offer in `cli.py`, and `--non-interactive`.
- **`work`:** blockers, the open pull request limit, approval, the status
  comment and notices, the `/wonka` commands and who may give them, and
  cancelling a running step.
- **`serve`:** signatures, routing each event, the queue, and cancels.
- **Trust and bots:** whose comments are read, and the bot run limit.
- **Packaging:** the built wheel and `wonka --version`.
- **CLI:** its behavior.

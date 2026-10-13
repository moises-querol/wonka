# Wonka: MVP Design

## Context and scope

Wonka is a Python CLI that turns a GitHub issue into an implementation plan,
then implements that plan on a branch of the issue's repository and opens a
draft pull request. Planning, implementing, and reviewing are LangChain agents
working on a clone; Wonka itself performs every git and GitHub operation.

Keep the MVP small: two commands, each in its own folder, one git wrapper, and
packaged prompts. There is no custom tool dispatcher, output schema, worktree,
rollback, or sandbox.

## Technology

- Python, LangChain, and the OpenAI Responses API, Anthropic Messages API,
  Xiaomi MiMo's OpenAI-compatible API, or a local Ollama server's
  OpenAI-compatible chat completions API, selected by model name.
- uv for package management; pytest for tests.
- git and the GitHub CLI (`gh`) for repositories, issues, and pull requests.
  `gh` authenticates with `GH_TOKEN` or its own stored login.
- Define `OPENAI_API_KEY` for OpenAI models, `ANTHROPIC_API_KEY` for Claude
  models, or `MIMO_API_KEY` for Xiaomi MiMo models in `.env`. A `WONKA_MODEL`
  beginning with `claude` selects Anthropic, one beginning with `mimo-` selects
  MiMo, one beginning with `ollama:` selects a local Ollama model (the prefix is
  stripped; no key is required and `OLLAMA_BASE_URL` defaults to
  `http://localhost:11434/v1`), and all other model names select OpenAI.
  Empty environment values are treated as unset so documented defaults apply.
- `.env` is loaded from the current working directory or its nearest parent,
  not from the installed package location.
- Reasoning effort defaults to `medium`.
- Prompts are packaged files in a `prompts` folder, not embedded in code.
  Commands read them only through `prompts.load(name)`, the single place to
  add user overrides later. Overrides must never be read from a cloned
  repository.

## File layout

```text
src/wonka/
  __init__.py
  cli.py          # argument parsing and error reporting
  settings.py     # environment-backed settings
  models.py       # simple factory for LangChain chat models
  workspace.py    # per-issue folder, its log, and its lock
  agent.py        # agent runner and plain model calls shared by the commands
  tools.py        # repository-scoped agent tools
  environment.py  # credential-free environment and dependency installation
  plan/
    command.py    # the plan command
  implement/
    command.py    # branch, trigger, and the order of the steps
    rounds.py     # implement, test, and review rounds
    requests.py   # text and audit log sent to the agents
    comments.py   # new review comments and their triage
    review.py     # review agent for the acceptance criteria
    publish.py    # commit, push, pull request, and reply
  git/
    command.py    # subprocess runner for git and gh
    repository.py # local operations on one clone
    github.py     # issues, comments, and pull requests
  prompts/
    plan.md
    implement.md
    review.md
    triage.md
    pull_request.md
    reply.md
tests/
  conftest.py     # local remotes and a fake GitHub
  test_cli.py
  test_models.py
  test_agent.py
  test_plan.py
  test_prompts.py
  test_implement.py
  test_tools.py
  test_environment.py
  test_git_repository.py
  test_git_github.py
  test_workspace.py
```

`models.py` owns provider resolution, required credential names, and model
construction. The CLI and agent use only its provider-agnostic simple-factory
API. Adding a provider requires one new branch in the factory rather than
changes to command or agent code.

## Git wrapper

`wonka.git` is the only package that runs `git` or `gh`. Commands call its
classes; the agent has no access to it.

- `Repository` wraps one local clone: open or clone, fetch, pull, push, find,
  create, and switch branches, rebase onto the default branch, commit, and
  read the pull request template. Its diff, changed files, and count of commits ahead
  always compare with the remote default branch, so callers never build a git
  reference. Clones are blobless (`--filter=blob:none`) so they are fast
  but keep full history. A rebase that conflicts is aborted and reported.
- `GitHub` wraps `gh api`: read an issue with its comments, add a comment, find
  or create a pull request (a draft by default), and read a pull request's
  conversation comments, file comments, and review summaries.
- `IssueReference` parses `https://github.com/<owner>/<repository>/issues/<n>`.
  Only github.com is supported, and `.` or `..` are rejected as owner or
  repository because both become folder names.
- Network git commands use `gh auth git-credential` as the credential helper
  for that process only. No token is stored in the clone or passed as an
  argument, and prompts are disabled so a missing credential fails fast.
- A comment is trusted when its author is an owner, member, or collaborator of
  the repository. Other comments are never passed to a model.

## Workspace

Each issue has its own folder below `WONKA_WORKSPACE` (default
`~/.wonka/workspace`), with its own clone, so issues of the same repository do
not share state:

```text
<owner>/<repository>/<number>/
  repo/       # the issue's clone, on the issue's branch
  plan.md
  log.json
  report.md   # the implementation agent's latest report
  run.lock    # process id of the command working on the issue
```

`plan` and `implement` hold `run.lock` while they work, so two commands never
change the same issue at once. A lock whose process no longer runs is taken
over.

### Log

`log.json` is the issue's status and the state `implement` resumes from. It is
replaced atomically after every agent step and every phase change. A log with
another `version` is rejected.

```json
{
  "version": 1,
  "repository": "acme/widgets",
  "issue": {"url": "...", "number": 42, "title": "Add a feature"},
  "branch": "42-add-a-feature",
  "status": "pr_open",
  "updated_at": "2026-10-14T10:05:40+00:00",
  "plan_sha256": "...",
  "head_commit": "...",
  "pull_request": {"number": 7, "url": "..."},
  "criteria": [{"criterion": "...", "met": true, "evidence": "..."}],
  "addressed_comments": [
    {"kind": "review_comment", "id": 1, "updated_at": "...", "action": "addressed"}
  ],
  "planning": {"usage": {}},
  "runs": [
    {
      "run": 1,
      "trigger": "plan",
      "started_at": "...",
      "finished_at": "...",
      "outcome": "published",
      "model_calls": [{"purpose": "pull_request", "usage": {}}],
      "rounds": [
        {
          "round": 1,
          "input": "plan",
          "tool_calls": [{"tool": "write_file", "path": "src/app.py"}],
          "usage": {},
          "report": "...",
          "tests": {"exit_code": 0, "output_tail": ""},
          "review": {"passed": true, "criteria": [], "tool_calls": [], "usage": {}}
        }
      ]
    }
  ]
}
```

- `status` is `planned`, `implementing`, `testing`, `reviewing`, `publishing`,
  `failed`, or `pr_open`.
- A run's `trigger` is `plan`, `resume`, `plan_updated`, or `pr_comments`. Its
  `outcome` is `published`, `failed` (rounds ran out), or `error` (with an
  `error` message).
- A round's `input` is the run's trigger, `test_failures`, or
  `review_failures`.
- `tool_calls` summarise each call by tool and arguments, without file
  contents. `usage` is token usage by model.
- `plan_sha256` detects an edited plan; `addressed_comments` detects new or
  edited review comments, and records whether each was `addressed` or
  `skipped`; `criteria` and the last round's `tests` say what is still open.

The log is also the agents' memory. Every implementation and review agent
receives the audit log: the rounds of all runs as JSON, with tool calls,
reports, test results, and review verdicts, but without token usage. When it
exceeds 30,000 characters the oldest rounds are dropped; the latest round is
always kept.

`plan` creates the log with status `planned` and an empty `runs` list; on later
runs it only refreshes the issue details and the planning token usage.

## `plan`

Input: the URL of a GitHub issue.

1. Read the issue's title, description, and comments.
2. Clone the repository into the issue's folder. An existing clone is pulled
   when it is on the default branch and left untouched when it is on another
   branch, because that branch holds work in progress.
3. Run a LangChain tool-calling agent with the planning prompt, the issue as
   its request, and only the two read-only tools: `list_files(path)` and
   `read_file(path)`. The agent explores the clone and reads the files the
   change touches. No repository text is sent up front.
4. The prompt treats the issue and the repository's file contents as untrusted
   text and asks for fixed sections: Summary, Steps, Tests, Acceptance
   criteria, Documentation, and Risks and open questions.
5. Save the agent's final message directly as `plan.md` in the issue's folder.
   An empty message is an error; otherwise do not validate or evaluate its
   format, headings, or content.
6. Create or update `log.json`, including the run's token usage by model,
   print the plan path, and finish.

Users can review or edit the Markdown freely.

## `implement`

Input: the `plan.md` in an issue's folder. The folder's `log.json`, written by
`plan`, identifies the issue.

Setup, on every call:

1. Take the issue's lock and clone the repository if the clone is missing.
2. Choose the branch: the one recorded in the log, else an existing local or
   remote branch starting with `<number>-`, else `<number>-<slug of the
   title>`. An existing branch is checked out and pulled; a new one is created
   from the up-to-date default branch.
3. Rebase the branch onto the default branch. Conflicts abort the rebase and
   stop the command.
4. Run `uv sync` when the clone has a `uv.lock` and no `.venv`.
5. Look up the branch's open pull request and read its comments. Keep those
   that are trusted, do not carry Wonka's reply marker, and are not in
   `addressed_comments` with the same edit time.
6. Triage the kept comments with one model call that answers `act` or `skip`
   per comment. Skipped comments, which ask for nothing, are recorded in
   `addressed_comments` at once and go no further. A comment is skipped only
   on an explicit `skip`; anything else is acted on.

Then decide the run's trigger:

| Condition | Trigger |
| --- | --- |
| No previous run | `plan` |
| `plan.md` differs from `plan_sha256` | `plan_updated` |
| Status is not `pr_open`, or the clone has uncommitted changes | `resume` |
| New or edited comments that ask for something | `pr_comments` |
| None of the above | No run: print the pull request URL and exit 0 |

Rounds, up to `WONKA_MAX_ROUNDS`:

1. Run the implementation agent with the four repository tools. Its request
   states why the round runs and carries the plan, any review comments, the
   files already changed, and the audit log. Each round is a new conversation;
   the audit log and the clone carry the state, within a call and across
   calls.
2. Save the agent's final message in the round's log entry and as `report.md`. A round that reaches the
   model-decision limit keeps its changes and continues to step 3.
3. Run the full pytest suite. A failure or timeout starts the next round.
4. Run the review agent. It is a separate agent with its own prompt,
   conversation, and model (`WONKA_REVIEW_MODEL`, defaulting to `WONKA_MODEL`),
   the read-only tools, and `record_criterion(criterion, met, evidence)`. It
   receives the plan, the diff against the default branch, and the audit log,
   and records one verdict per acceptance criterion. Its prompt treats the
   audit log as a guide to where to look, not as evidence. An unmet criterion, no verdict at all, or a review cut short by
   the decision limit starts the next round.

Finish:

- When the tests pass and every criterion is met, publish. Without a pull
  request, one model call writes a Conventional Commits title and a
  description that follows the repository's pull request template when one
  exists (`.github/`, the root, or `docs/`); an invalid title falls back to
  `feat: <issue title>`, and `Closes #<number>` is added when missing. Commit
  everything, push with `--force-with-lease` (the rebase may have rewritten
  the branch), and open the pull request as a draft. With an existing pull
  request, commit as `fix: address review comments (#<number>)` or
  `feat: update implementation (#<number>)` and push.
- After addressing comments, one model call writes a short reply that is
  posted as a single conversation comment ending in a hidden marker, and the
  comments are added to `addressed_comments`.
- When nothing was committed and no pull request exists, fail: the agent
  changed nothing.
- When the rounds run out, set status `failed`, print what still fails, exit 1,
  and push nothing. Changes stay in the clone.
- Any error marks the run's outcome `error` in the log and is re-raised.

`run_command` executes in the clone with a per-command timeout; a timeout is
reported to the agent as text. Pytest uses the clone's `.venv/bin/python` when
available, otherwise the running interpreter. All tools live in `tools.py`,
which also holds the directory walker and exclusion list behind `list_files`.
`agent.py` builds every agent, enforces the model-decision limit, and reports
tool calls and token usage after each step, including when the agent ends with
an error.

## Agent and tool boundaries

- `plan` and `implement` are both agentic. The planning and review agents can
  only list and read files; the implementation agent can also write files and
  run pytest. Comment triage, pull request text, and replies are plain model
  calls without tools.
- `write_file` rejects paths under `.github/workflows`.
- Issue text, review comments, plans, and repository file contents are
  untrusted. Prompts say so, and comments from people without a role in the
  repository never reach a model.
- Neither agent has network, Git, deployment, package-installation, or arbitrary
  filesystem tools. Git and GitHub operations are performed by the commands
  through `wonka.git`, never by an agent.
- File paths must resolve within the selected repository. Reject path
  traversal, links that lead outside it, and attempts to read/write excluded
  files.
- `run_command` is restricted to the target repository and intended for test and
  development commands. The initial MVP permits pytest commands only. `pytest`,
  `python -m pytest`, and `uv run pytest` are all executed as
  `<python> -m pytest`; `uv` itself is never invoked, so the tool cannot sync or
  install packages.
- These boundaries limit the tool interface, not the code under test. Pytest
  and `uv sync` execute the cloned repository's code with the user's
  permissions, including network and filesystem access. The tools are not a
  sandbox.
- Pytest and `uv sync` run with an environment stripped of variables ending in
  `_TOKEN`, `_API_KEY`, `_SECRET`, or `_PASSWORD`, so the GitHub token and
  provider keys are not inherited. Credentials stored in files, such as a
  `gh auth login` session, are still readable by that code.
- There are no LangChain graphs, output parsers, schemas, or custom tool
  dispatchers. The agents' only memory is the audit log.

## Configuration and failure behavior

| Setting | Default |
| --- | --- |
| `WONKA_MAX_ITERATIONS` | `5` model decisions per agent run (planning, each implementation round, each review) |
| `WONKA_REVIEW_MODEL` | `WONKA_MODEL`; the review agent's model |
| `WONKA_MAX_ROUNDS` | `3` implement, test, and review rounds per `implement` invocation |
| `WONKA_MODEL_TIMEOUT_SECONDS` | `120` seconds |
| `WONKA_COMMAND_TIMEOUT_SECONDS` | `300` seconds per pytest, git, or `uv sync` command |
| `WONKA_WORKSPACE` | `~/.wonka/workspace` |
| `GH_TOKEN` | unset; `gh` falls back to its stored login |

- Model retries are disabled. `WONKA_MAX_ITERATIONS` counts model decisions,
  not tool calls. An internal LangChain recursion limit is a separate safety
  backstop and is not user-configurable.
- The key matching the selected provider is required (`OPENAI_API_KEY` for
  OpenAI, `ANTHROPIC_API_KEY` for Claude, and `MIMO_API_KEY` for MiMo; Ollama
  needs none, so `required_api_key` returns `None`). If it is
  missing, exit with a clear CLI error before creating a model client.
- If the configured model is unavailable to the API key, exit with a clear CLI
  error that directs the user to set `WONKA_MODEL`.
- If OpenAI reports a rate limit or exhausted quota, exit with a clear CLI error
  that directs the user to retry later or check API billing.
- If Anthropic rejects a request because the account credit balance is too low,
  exit with a clear CLI error that directs the user to purchase credits or
  upgrade their Anthropic plan. Other Anthropic invalid-request errors are
  reported with the provider's message.
- If a `git` or `gh` command fails, is missing, or times out, exit with a clear
  CLI error that includes the command's message.
- If the planning agent reaches its model-decision limit, exit nonzero with a
  clear CLI error; no plan is written. In `implement` the limit ends the round,
  not the command.
- Unexpected errors and timeouts propagate without custom recovery.
- Progress and command output go to stderr; the saved plan path or command
  outcome goes to stdout.
- Commands execute with the user's permissions. No sandbox, worktrees,
  rollback, deployment, or custom isolation are provided.

## Verification

Use pytest with mocked LangChain model and agent responses. Git operations run
against temporary local remotes, and `gh` is replaced by canned responses, so
tests need neither network nor a GitHub token. The agent runner is also
exercised with a real LangChain agent driven by a scripted model. Cover raw
plan persistence, the issue workspace, log, and lock, git and GitHub wrapper
operations, the implement triggers, rounds, publishing, and replies,
credential stripping, tool-scoped
file reads and writes, rejected out-of-repository paths, the planning agent's
read-only tool set, pytest command execution, usage and report persistence, iteration
exhaustion, error propagation, provider selection, and CLI behavior. Routine
tests do not require API credentials or paid requests.

# Wonka: MVP Design

## Context and scope

Wonka is a Python CLI that turns a GitHub issue into an implementation plan,
then applies that plan to a clone of the issue's repository. Planning and
implementing are both LangChain agents working on the clone.

Keep the MVP small: two commands, each in its own folder, one git wrapper, and
packaged prompts. There is no custom tool dispatcher, output schema, validation
worker, worktree, or rollback.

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
  workspace.py    # per-issue folder and its log
  agent.py        # tool-calling agent runner shared by both commands
  tools.py        # repository-scoped agent tools
  plan/
    command.py    # the plan command
  implement/
    command.py    # the implement command
  git/
    command.py    # subprocess runner for git and gh
    repository.py # local operations on one clone
    github.py     # issues, comments, and pull requests
  prompts/
    plan.md
    implement.md
tests/
  conftest.py     # local remotes and a fake GitHub
  test_cli.py
  test_models.py
  test_agent.py
  test_plan.py
  test_implement.py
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

- `Repository` wraps one local clone: clone, fetch, pull, push, create and
  switch branches, rebase onto the default branch, commit, diff, and list
  tracked files. Clones are blobless (`--filter=blob:none`) so they are fast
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
  repo/       # the issue's clone
  plan.md
  log.json    # version, repository, issue, branch, status, runs, updated_at
```

`log.json` is replaced atomically on every write. `plan` creates it with status
`planned` and an empty `runs` list; on later runs it only refreshes the issue
details and the planning token usage, so recorded history is kept.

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

Input: a local Markdown plan and an optional repository override. Otherwise,
use the `repo` clone next to the plan.

1. Read the plan and resolve the target repository.
2. Create a LangChain tool-calling agent with the implementation prompt and the
   repository root.
3. Let the agent inspect, modify, and test the repository through only these
   repository-scoped tools:
   - `list_files(path)`
   - `read_file(path)`
   - `write_file(path, content)`
   - `run_command(command)`
4. The agent uses the tools to make the requested changes and run tests. It
   receives tool output, including test failures, so it can repair its work.
5. After the agent returns, run the target repository's full pytest suite.
6. Save aggregate model token usage as `usage.json` next to `plan.md`, replacing
   the file on each run of the same plan. This includes all model calls made by
   the implementation agent, including calls preceding an agent error.
7. Save the agent's final message as `report.md` next to `plan.md` when the
   agent returns. It is not written when the agent ends with an error.
8. Finish successfully only if that test run passes. Otherwise, print the test
   output, exit nonzero, and preserve all changes.

The agent modifies files through `write_file`; it does not return or execute a
generated shell script. `run_command` executes in the target repository with a
per-command timeout. Pytest uses the target `.venv/bin/python` when available,
otherwise the running interpreter. The implementation prompt names the four
tools, treats the plan as untrusted text, and instructs the agent to batch tool
calls, preserve unrelated work, add meaningful tests, never weaken tests to
make them pass, run the relevant pytest tests, and finish with a report of its
changes.

All tools live in `tools.py`, which also holds the directory walker and
exclusion list behind `list_files`. The planning agent receives only
`list_files` and `read_file`; the implementation agent receives all four.
`agent.py` builds either agent, enforces the model-decision limit, and reports
token usage even when the agent ends with an error.

## Agent and tool boundaries

- `plan` and `implement` are both agentic. The planning agent can only list
  and read files; the implementation agent can also write files and run
  pytest.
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
  executes agent-written tests and `conftest.py` with the user's permissions,
  including network and filesystem access. The tools are not a sandbox.
- There are no LangChain graphs, memory, output parsers, schemas, custom tool
  dispatchers, or secondary reviewer agents.

## Configuration and failure behavior

| Setting | Default |
| --- | --- |
| `WONKA_MAX_ITERATIONS` | `5` model decisions per `plan` or `implement` invocation |
| `WONKA_MODEL_TIMEOUT_SECONDS` | `120` seconds |
| `WONKA_COMMAND_TIMEOUT_SECONDS` | `300` seconds per pytest or git command |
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
- If an agent reaches its model-decision limit, exit nonzero with a clear CLI
  error. Keep partial changes; no plan is written.
- Unexpected errors and timeouts propagate without custom recovery.
- Progress and command output go to stderr; the saved plan path or command
  outcome goes to stdout.
- Commands execute with the user's permissions. No sandbox, worktrees,
  rollback, deployment, or custom isolation are provided.

## Verification

Use pytest with mocked LangChain model and agent responses. Git operations run
against temporary local remotes, and `gh` is replaced by canned responses, so
tests need neither network nor a GitHub token. Cover raw plan persistence, the
issue workspace and log, git and GitHub wrapper operations, tool-scoped
file reads and writes, rejected out-of-repository paths, the planning agent's
read-only tool set, pytest command execution, usage and report persistence, iteration
exhaustion, error propagation, provider selection, and CLI behavior. Routine
tests do not require API credentials or paid requests.

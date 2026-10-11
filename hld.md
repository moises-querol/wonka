# Wonka: MVP Design

## Context and scope

Wonka is a Python CLI that turns a local design document into an implementation
plan, then uses a LangChain agent to apply that plan directly to a local
repository. Its initial use case is improving its own code, but any local
repository path is supported.

Keep the MVP small: two commands, one shared LangChain integration module, and
two packaged prompts. There is no custom tool dispatcher, output schema,
process abstraction, validation worker, worktree, rollback, or Git integration.

## Technology

- Python, LangChain, and either the OpenAI Responses API or Anthropic Messages
  API, selected by model name.
- uv for package management; pytest for tests.
- Define `OPENAI_API_KEY` for OpenAI models or `ANTHROPIC_API_KEY` for Claude
  models in `.env`. A `WONKA_MODEL` beginning with `claude` selects Anthropic;
  all other model names select OpenAI.
- Reasoning effort defaults to `medium`.
- Prompts are packaged files in a `prompts` folder, not embedded in code.

## File layout

```text
src/wonka/
  __init__.py
  cli.py        # commands, settings, and plan persistence
  models.py     # simple factory for LangChain chat models
  agent.py      # implementation-agent setup
  tools.py       # removable local repository context and implementation tools
  prompts/
    plan.md
    implement.md
tests/
  test_cli.py
```

Keep repository collection and subprocess helpers as private functions in
`cli.py` or `agent.py` until they demonstrably need to be shared.

`models.py` owns provider resolution, required credential names, and model
construction. The CLI and agent use only its provider-agnostic simple-factory
API. Adding a provider requires one new branch in the factory rather than
changes to command or agent code.

## `plan`

Input: a local design document and a repository path, defaulting to the current
directory.

1. Read the design document and a bounded selection of repository text,
   excluding credentials, dependencies, and generated files.
2. Make one LangChain model request using the planning prompt.
3. Save the returned text directly as `plan.md` in a unique temporary folder.
   Do not validate or evaluate its format, headings, or content.
4. Save the absolute repository path separately as `repository.txt`, print the
   plan path, and finish.

The temporary folder survives command completion. Users can review or edit the
Markdown freely. Preserve the companion repository file when moving a plan, or
supply an explicit repository to `implement`.

## `implement`

Input: a local Markdown plan and an optional repository override. Otherwise,
use the path in the companion `repository.txt` file.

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
7. Finish successfully only if that test run passes. Otherwise, print the test
   output, exit nonzero, and preserve all changes.

The agent modifies files through `write_file`; it does not return or execute a
generated shell script. `run_command` executes in the target repository with a
per-command timeout. Pytest uses the target `.venv/bin/python` when available,
otherwise the running interpreter, so self-modification tests select the target
checkout. The implementation prompt instructs the agent to preserve unrelated
work, add meaningful tests, and run the relevant pytest tests before finishing.

## Agent and tool boundaries

- `plan` is one non-agentic LangChain model invocation.
- `implement` is the only agentic flow.
- The agent has no network, Git, deployment, package-installation, or arbitrary
  filesystem tools.
- File paths must resolve within the selected repository. Reject path traversal
  and attempts to read/write excluded files.
- `run_command` is restricted to the target repository and intended for test and
  development commands. The initial MVP permits pytest commands only.
- There are no LangChain graphs, memory, output parsers, schemas, custom tool
  dispatchers, or secondary reviewer agents.

## Configuration and failure behavior

| Setting | Default |
| --- | --- |
| `WONKA_MAX_ITERATIONS` | `5` model decisions per `implement` invocation |
| `WONKA_MODEL_TIMEOUT_SECONDS` | `120` seconds |
| `WONKA_COMMAND_TIMEOUT_SECONDS` | `300` seconds per command |

- Model retries are disabled. `WONKA_MAX_ITERATIONS` counts model decisions,
  not tool calls. An internal LangChain recursion limit is a separate safety
  backstop and is not user-configurable.
- The key matching the selected provider is required (`OPENAI_API_KEY` for
  OpenAI and `ANTHROPIC_API_KEY` for Claude). If it is missing, exit with a
  clear CLI error before creating a model client.
- If the configured model is unavailable to the API key, exit with a clear CLI
  error that directs the user to set `WONKA_MODEL`.
- If OpenAI reports a rate limit or exhausted quota, exit with a clear CLI error
  that directs the user to retry later or check API billing.
- If Anthropic rejects a request because the account credit balance is too low,
  exit with a clear CLI error that directs the user to purchase credits or
  upgrade their Anthropic plan.
- If the agent reaches its model-decision limit, exit nonzero with a clear CLI
  error. Keep partial changes.
- Unexpected errors and timeouts propagate without custom recovery.
- Progress and command output go to stderr; the saved plan path or command
  outcome goes to stdout.
- Commands execute with the user's permissions. No sandbox, Git commits,
  worktrees, rollback, deployment, resumable sessions, or custom isolation are
  provided.
- For self-modification, use a separately installed runner when dependency
  isolation is needed. There is no custom isolation preflight or runtime
  reloading.

## Verification

Use pytest with mocked LangChain model and agent responses plus temporary
repositories. Cover raw plan persistence, repository selection, tool-scoped
file reads and writes, rejected out-of-repository paths, pytest command
execution, repair after failed tests, iteration exhaustion, error propagation,
and CLI behavior. Routine tests do not require API credentials or paid
requests.

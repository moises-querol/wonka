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

- Python, LangChain, and the OpenAI Responses API, Anthropic Messages API,
  Xiaomi MiMo's OpenAI-compatible API, or a local Ollama server's
  OpenAI-compatible chat completions API, selected by model name.
- uv for package management; pytest for tests.
- Define `OPENAI_API_KEY` for OpenAI models, `ANTHROPIC_API_KEY` for Claude
  models, or `MIMO_API_KEY` for Xiaomi MiMo models in `.env`. A `WONKA_MODEL`
  beginning with `claude` selects Anthropic, one beginning with `mimo-` selects
  MiMo, one beginning with `ollama:` selects a local Ollama model (the prefix is
  stripped; no key is required and `OLLAMA_BASE_URL` defaults to
  `http://localhost:11434/v1`), and all other model names select OpenAI.
  Empty environment values are treated as unset so documented defaults apply.
- `.env` is loaded from the current working directory or its nearest parent,
  not from the installed package location, so an installed runner uses the
  checkout it is run from.
- Reasoning effort defaults to `medium`.
- Prompts are packaged files in a `prompts` folder, not embedded in code.

## File layout

```text
src/wonka/
  __init__.py
  cli.py        # commands, settings, and plan persistence
  models.py     # simple factory for LangChain chat models
  agent.py      # implementation-agent setup
  tools.py      # removable local repository context and implementation tools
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
   excluding credentials, dependencies, tool caches (`.pytest_cache`,
   `.ruff_cache`), and generated files. Excluded folders are pruned during the
   walk rather than traversed, and dependency lock files are left out of the
   planning context (the agent can still list and read them).
2. Make one LangChain model request using the planning prompt. The prompt
   treats the design document as untrusted text and asks for fixed sections:
   Summary, Steps, Tests, Documentation, and Risks and open questions.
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
7. Save the agent's final message as `report.md` next to `plan.md` when the
   agent returns. It is not written when the agent ends with an error.
8. Finish successfully only if that test run passes. Otherwise, print the test
   output, exit nonzero, and preserve all changes.

The agent modifies files through `write_file`; it does not return or execute a
generated shell script. `run_command` executes in the target repository with a
per-command timeout. Pytest uses the target `.venv/bin/python` when available,
otherwise the running interpreter, so self-modification tests select the target
checkout. The implementation prompt names the four tools, treats the plan as
untrusted text, and instructs the agent to batch tool calls, preserve unrelated
work, add meaningful tests, never weaken tests to make them pass, run the
relevant pytest tests, and finish with a report of its changes.

## Agent and tool boundaries

- `plan` is one non-agentic LangChain model invocation.
- `implement` is the only agentic flow.
- The agent has no network, Git, deployment, package-installation, or arbitrary
  filesystem tools.
- File paths must resolve within the selected repository. Reject path traversal
  and attempts to read/write excluded files.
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
| `WONKA_MAX_ITERATIONS` | `5` model decisions per `implement` invocation |
| `WONKA_MODEL_TIMEOUT_SECONDS` | `120` seconds |
| `WONKA_COMMAND_TIMEOUT_SECONDS` | `300` seconds per command |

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
execution, planning-context exclusions, usage and report persistence, iteration
exhaustion, error propagation, provider selection, and CLI behavior. Routine
tests do not require API credentials or paid requests.

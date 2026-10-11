# Wonka

Wonka turns a local design document into an implementation plan and can apply
that plan to a local repository through a LangChain agent.

## Setup

Requirements: Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
cp .env.example .env
```

Set `WONKA_MODEL` and the matching provider key in `.env`: `OPENAI_API_KEY` for
OpenAI models or `ANTHROPIC_API_KEY` for Claude models (a model name beginning
with `claude`). Choose a model available to that provider account. Optional
settings are documented in `.env.example`.
`WONKA_MAX_ITERATIONS` is the maximum number of model decisions during one
implementation run; file and pytest tool calls do not count against it.

Run the CLI without installing it globally:

```bash
uv run wonka --help
```

## Commands

Create a plan from a design document. The repository defaults to the current
directory.

```bash
uv run wonka plan hld.md --repository /path/to/repository
```

Wonka prints the path to a temporary `plan.md` file. Its neighbouring
`repository.txt` stores the resolved repository path. Review or edit the plan
before applying it.

Apply a plan:

```bash
uv run wonka implement /tmp/wonka-<id>/plan.md
```

Override the repository recorded next to the plan when needed:

```bash
uv run wonka implement /tmp/wonka-<id>/plan.md \
  --repository /path/to/repository
```

The implementation agent can list, read, and write files inside the selected
repository and run pytest commands. It cannot access `.env`, `.git`, `.venv`,
or dependency directories, and it cannot run arbitrary commands. Wonka always
runs the full pytest suite after the agent finishes; it reports success only
when that final test run passes.

Each implementation run writes aggregated model token usage to `usage.json`
next to its `plan.md`. It is overwritten when the same plan is run again. The
file groups input, output, cached, and reasoning-token details by model when
the provider reports them.

For example, to use Claude:

```bash
ANTHROPIC_API_KEY=your-key
WONKA_MODEL=claude-sonnet-4-5
```

## Self-modification

Run a separately installed copy of Wonka against this checkout. That keeps the
running CLI isolated from the source files it edits.

```bash
cd /home/moises/Projects/Wonka
uv tool install --force --from . wonka
uv sync

wonka plan hld.md --repository /home/moises/Projects/Wonka
wonka implement /tmp/wonka-<id>/plan.md \
  --repository /home/moises/Projects/Wonka
```

The target checkout's `.venv/bin/python` is used for pytest when it exists, so
tests import the code that the agent has just changed. Reinstall the tool after
you want future runner invocations to include the checkout's latest changes.

## Development

```bash
uv run ruff check src/ tests/
uv run pytest
```

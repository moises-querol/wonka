# CLAUDE.md
Project guidance lives in `AGENTS.md`, shared with other coding agents; it
is imported here so it always loads:

@AGENTS.md

# Scope the task, then pick the model
Scope every task before writing code, and state the result in one or two
lines: what changes, which modules it touches, which contracts
(configuration options, CLI commands, prompts, agent tools, workspace state,
security boundaries) it affects, and which test files cover it. Then
implement it the way that scope calls for:

- **Sonnet**, done inline, for low-effort work: the change is fully
  specified, stays inside one module, and changes no contract. Typical cases:
  documentation, renames, formatting and lint fixes, tests for existing
  behaviour, configuration entries, a bug fix whose cause is already known.
- **Opus**, delegated, for high-effort work: the change crosses modules,
  touches the sandbox, security boundaries, agent tools or prompts, git and
  GitHub operations, conflict resolution, webhooks or parallel work on many issues,
  needs a design decision or a `docs/ARCHITECTURE.md` update, or is a bug
  whose cause is still unknown.

How to apply it:

- The scoping session does Sonnet-level work itself, inline, with no
  subagent: a subagent starts cold and reads again what the session has
  already read.
- The scoping session delegates Opus-level work to a subagent through the
  Agent tool with `model: opus`. The brief carries the scope, the exact files
  and line ranges to read, so the subagent does not search again, the
  `AGENTS.md` rules that apply and the tests to run. If the session cannot
  delegate, it states the scope and the chosen model before it starts.
- A task with parts of different effort is split, and each part is handled
  its own way.
- When in doubt between the two, choose Opus. If inline work fails its tests
  twice, or the scope turns out larger than stated, stop, rescope and
  delegate it to Opus.
- The scoping session reviews the diff and runs the tests and lint from
  `AGENTS.md` before reporting the task done, whoever wrote it.

# Manage Wonka
Wonka has no UI: manage it with the `wonka` CLI on its host, or with `gh`
from anywhere. `docs/GUIDE.md` holds the details: search it for the command
or label.

- Read its state: `wonka status --json` (`--all` adds finished issues),
  `wonka status --history <owner>/<repository>` (finished issues' figures,
  to estimate a milestone from), `wonka usage` (today's tokens and limit;
  `--by model`), `wonka status <owner>/<repository>#<number>`,
  `wonka status --lessons <owner>/<repository>`, `wonka doctor [<owner>/<repository>]`.
- Short flags: `-p` plan, `-a` apply, `-w` work, `-s` status, `-d` doctor,
  `-u` usage, as in `wonka -s --json`.
- Hand over an issue: add the `wonka` label.
- Steer it: a comment whose first line is `/wonka apply`, `/wonka plan
  <guidance>`, `/wonka cancel` or `/wonka help`.
- Follow it: the issue's status comment and its `wk-` labels; `wk-stuck`
  waits for a person.
- Ask before you label or comment: each one acts on the live instance.

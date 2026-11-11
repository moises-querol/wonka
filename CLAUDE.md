# CLAUDE.md
Project guidance lives in `AGENTS.md`, shared with other coding agents; it
is imported here so it always loads:

@AGENTS.md

# Scope the task, then pick the model
Scope every task before writing code, and state the result in one or two
lines: what changes, which modules it touches, which contracts
(configuration options, CLI commands, prompts, agent tools, workspace state,
security boundaries) it affects, and which test files cover it. Then
implement with the model that scope calls for:

- **Sonnet** for low-effort work: the change is fully specified, stays
  inside one module, and changes no contract. Typical cases: documentation,
  renames, formatting and lint fixes, tests for existing behaviour,
  configuration entries, a bug fix whose cause is already known.
- **Opus** for high-effort work: the change crosses modules, touches the
  sandbox, security boundaries, agent tools or prompts, git and GitHub
  operations, conflict resolution, webhooks or parallel work on many issues,
  needs a design decision or a `docs/ARCHITECTURE.md` update, or is a bug
  whose cause is still unknown.

How to apply it:

- The session that scopes the task delegates the implementation to a
  subagent through the Agent tool (`model: sonnet` or `model: opus`), with
  a brief that carries the scope, the files, the `AGENTS.md` rules that
  apply and the tests to run. If the session cannot delegate, it states the
  scope and the chosen model before it starts.
- A task with parts of different effort is split, and each part goes to its
  own model.
- When in doubt between the two, choose Opus. If a Sonnet implementation
  fails its tests twice, or the scope turns out larger than stated, stop,
  rescope and hand it to Opus.
- The scoping session reviews the diff and runs the tests and lint from
  `AGENTS.md` before reporting the task done, whichever model wrote it.

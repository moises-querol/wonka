# Setup and commands
See `CONTRIBUTING.md`. Keep test runs to the smallest subset that covers the
change, and never run the whole `make test`:
- Run the test files of the modules you changed, such as
  `uv run pytest -q tests/apply/test_draft.py`, or narrow them further with
  `-k` while you iterate.
- Run the tests of other modules only when one of them fails because of your
  change or mocks the code you changed; find those with `grep`, not by
  running whole folders.
- When the change touches only Markdown documentation, skip the tests and run
  `make docs` instead.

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
  subagent on the chosen model, with a brief that carries the scope, the
  files, the rules from this file that apply and the tests to run. If the
  session cannot delegate, it states the scope and the chosen model before
  it starts.
- A task with parts of different effort is split, and each part goes to its
  own model.
- When in doubt between the two, choose Opus. If a Sonnet implementation
  fails its tests twice, or the scope turns out larger than stated, stop,
  rescope and hand it to Opus.
- The scoping session reviews the diff and runs the tests and lint above
  before reporting the task done, whichever model wrote it.

# Code style
- Python: PEP 8 with type hints.
- Place all imports at the top of their module; do not import inside functions
  or other runtime scopes.
- Format with Ruff, and run `make lint` before you finish; CI fails on any
  file `ruff format --check src/ tests/` would change. Where `make` cannot
  run, run `ruff check src/ tests/` and `ruff format --check src/ tests/`.
- Add meaningful tests for new features.

# Commits
Follow [Conventional Commits 1.0.0](https://www.conventionalcommits.org/en/v1.0.0/#summary):

```text
<type>[optional scope][!]: <description>

[optional body]

[optional footer(s)]
```

- `fix:` patches a bug; `feat:` adds a feature.
- Other types are allowed: `build`, `chore`, `ci`, `docs`, `style`,
  `refactor`, `perf`, `test`.
- The scope is a noun naming the affected part: `feat(git): add rebase`.
- Mark a breaking change with `!` before the colon, or with a
  `BREAKING CHANGE: <description>` footer. It can go with any type.
- Footers follow the git trailer format, for example `Refs: #42`.
- Keep the message short. The subject says what changed, in at most 100
  characters. Add a body only when the subject cannot say why, and write it
  as a few short `- ` bullet points, one change or reason each, not
  paragraphs.

# Documentation
- Update `docs/GUIDE.md` when a user-facing command, setup step, configuration
  option, or workflow changes.
- Add a new configuration option to `config.example.toml` too.
- Before finishing any user-facing change, read all of `README.md` and fix
  every sentence the change made false: the feature list, the first-time
  setup, the first-issue walkthrough, and the command table. A change to what
  a command does counts, not only a new command. Keep it short.
- An issue's documentation criteria are a minimum: check all three documents
  whatever the issue names.
- Update `docs/ARCHITECTURE.md` when the architecture, file layout, agent capabilities, or
  security boundaries change.
- Update `CONTRIBUTING.md` when the development setup or a `make` target
  changes.
- State each fact in one of `README.md`, `docs/GUIDE.md`, `docs/ARCHITECTURE.md`,
  `docs/FAQ.md`, or `CONTRIBUTING.md`, never in two, and do not link to sections of another
  document, so a change is edited in one place. Before adding a fact to one,
  search the others: if one already states it, change it there or refer to
  that document by name instead of repeating it.
- Keep command examples accurate and runnable.
- Add a new page under `docs/` to the `nav` in `mkdocs.yml`, and check the
  site with `make docs`, which fails on a link to a missing page or heading.

# Security
- Never commit .env files
- Store secrets in environment variables
- Do not install dependencies or modify environment configuration while
  implementing a plan.

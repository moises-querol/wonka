# This repository is public
Everything in a tracked file or a commit stays world-readable in the git
history; a later commit cannot take it back. Never put any of these in a
tracked file, a fixture or a commit message:
- Credentials, even expired or fake-looking ones. A test uses an obviously
  fake value. A committed secret is one to rotate, not to delete.
  `CONTRIBUTING.md` says where a fake credential that trips the secret scan
  goes.
- Deployment details: hostnames, IP addresses, a GitHub App's or
  installation's ID, key file names, and paths under a person's home folder.
  Fixtures use placeholders.
- Personal data: email addresses, people's names, and GitHub logins other
  than the project's own.
- References to private repositories and local folders. Refer to a private
  issue only when the text makes sense without opening it.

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

# Code style
- Python: PEP 8 with type hints.
- Place all imports at the top of their module; do not import inside functions
  or other runtime scopes. Two exceptions keep the model SDKs out of
  commands that call no model: `wonka.cli` imports a command's module when the
  command runs, and `wonka.clean.retention.learn_merged` imports the learning
  step when it runs. "Model SDKs" in `docs/ARCHITECTURE.md` says which modules
  may import an SDK.
- Format with Ruff, and run `make lint` before you finish; it runs pyright,
  then the `.pre-commit-config.yaml` hooks on every file, and CI fails
  on any file a hook would change. Where `make` cannot run, run
  `uv run pre-commit run --all-files` and `uv run pyright`.
- Add meaningful tests for new features.
- Fix a bug test first: write a test that reproduces it and see it fail, then
  fix the code and see the same test pass.
- Keep a module under about 800 lines. Split it by concern before it grows
  past that, and split its test file the same way.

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
- The user guide is one document in several files: a page per topic in
  `docs/guide/`, and `docs/GUIDE.md`, which only links to them. Update the
  matching page when a user-facing command, setup step, configuration option,
  or workflow changes.
- Add a new configuration option to `config.example.toml` too.
- Before finishing any user-facing change, read all of `README.md` and fix
  every sentence the change made false: the feature list, the first-time
  setup, the first-issue walkthrough, and the command table. A change to what
  a command does counts, not only a new command. Keep it short.
- Do not read the whole user guide or the whole of `docs/ARCHITECTURE.md`.
  Search `docs/guide/` and that file with `grep` for the command, option,
  setting, or behaviour that changed, and read only the matching sections.
- An issue's documentation criteria are a minimum: check all three documents
  whatever the issue names, `README.md` whole and the other two by search.
- Update `docs/ARCHITECTURE.md` when the architecture, file layout, agent capabilities, or
  security boundaries change.
- Update `CONTRIBUTING.md` when the development setup or a `make` target
  changes.
- State each fact in one of `README.md`, the user guide, `docs/ARCHITECTURE.md`,
  `docs/FAQ.md`, or `CONTRIBUTING.md`, never in two, and do not link to sections of another
  document, so a change is edited in one place. The guide's pages may link to
  each other's sections. Before adding a fact to one, search the others: if one
  already states it, change it there or refer to that document by name instead
  of repeating it.
- Keep command examples accurate and runnable.
- Add a new page under `docs/` to the `nav` in `mkdocs.yml`, and check the
  site with `make docs`, which fails on a link to a missing page or heading.

# Security
- Never commit .env files
- Store secrets in environment variables
- Do not install dependencies or modify environment configuration while
  implementing a plan.

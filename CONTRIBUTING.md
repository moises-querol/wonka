# Contributing to Wonka

## Set up

Work from a checkout:

```bash
git clone https://github.com/moises-querol/wonka.git
cd wonka
make install
```

`make install` checks for git, the GitHub CLI, make, curl, and uv, installs
what is missing with apt, dnf, or Homebrew (without make, run
`./install.sh`), and installs the checkout's `wonka` command. `make
reinstall` replaces the installed command with the checkout's current code,
and `make update` pulls the latest code first.

`uv run` creates and updates the development environment by itself, so tests
and lint need no install step. Use `uv run wonka` to run the checkout's code
directly instead of the installed command.

## Commands

```bash
make test       # uv run pytest -n auto
make lint       # what CI runs: Ruff check and format check, then pyright, changing nothing
make docs       # build the documentation site into site/, failing on broken links
make docs-serve # preview the documentation site locally
make image-python  # build the image that runs Python repositories' code, with Podman
make push-python   # build that image and push it to GHCR, tagged with the version in pyproject.toml, once logged in with podman login ghcr.io
```

## Release a version

Wonka is published to PyPI as `wonka-factory`; the import package and the
command stay `wonka`. To release:

1. Bump the version, such as `uv version --bump patch` (or `minor`, `major`).
2. Commit, tag `v<version>`, and push the tag:

   ```bash
   git commit -am "chore: release $(uv version --short)"
   git tag "v$(uv version --short)"
   git push origin main "v$(uv version --short)"
   ```

3. `.github/workflows/publish.yml` builds the distributions, uploads them to
   TestPyPI, and waits. Approve the `pypi` deployment on the run's page to
   upload the same files to PyPI.

Once PyPI has the release, the run's last job builds and publishes the
`ghcr.io/moises-querol/wonka` and `ghcr.io/moises-querol/wonka-python` images
to GHCR; `docs/ARCHITECTURE.md` describes the tags they get and what each image
contains.

A tag that does not match the version in `pyproject.toml` fails the build
and publishes nothing.

### One-time release setup

Only a maintainer can do this, in the PyPI, TestPyPI, and GitHub settings:

1. On PyPI, under **Your account → Publishing → Add a new pending
   publisher**, add a GitHub publisher for the project `wonka-factory`:
   owner `moises-querol`, repository `wonka`, workflow `publish.yml`,
   environment `pypi`.
2. On TestPyPI, add the same pending publisher with environment `testpypi`.
3. In the repository's **Settings → Environments**, create `testpypi`, and
   `pypi` with **Required reviewers** set to the maintainers who approve
   releases.

The first upload turns each pending publisher into the project's trusted
publisher. No PyPI token is stored anywhere.

## Agent skills

Each folder under [`skills/`](skills/) is one skill in the Agent Skills
format: a `SKILL.md` whose front matter has only the format's fields, with
`name` matching the folder. `tests/test_skills.py` checks that. Write skills
any agent can follow:

- Name commands, such as `gh issue create`, never one agent's tool names.
- Say what to do when the agent cannot run commands, such as giving the user
  the text and a link.
- Keep them standalone: no Wonka, uv, or packages. A script may use `python3`
  with its standard library only.

## Issues, commits, and pull requests

Issues and pull requests use the templates in [`.github/`](.github/). Code
style, commit messages, and documentation rules are in
[`AGENTS.md`](AGENTS.md), which coding agents read too.

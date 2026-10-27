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
make tf-check   # check the Terraform files without AWS credentials
make docs       # build the documentation site into site/, failing on broken links
```

## Issues, commits, and pull requests

Issues and pull requests use the templates in [`.github/`](.github/). Code
style, commit messages, and documentation rules are in
[`AGENTS.md`](AGENTS.md), which coding agents read too.

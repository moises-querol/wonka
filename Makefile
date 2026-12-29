.DEFAULT_GOAL := help

.PHONY: help install reinstall update test test-shell test-slow lint docs docs-serve

DOCS_ADDR ?= localhost:8000

help: ## Show the available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "%-12s %s\n", $$1, $$2}'

install: ## Install missing dependencies and the wonka command, run wonka setup, then install the commit hook
	./install.sh
	uv run pre-commit install

reinstall: ## Replace the installed wonka command with the checkout's current code
	uv tool install --force --reinstall .

update: ## Pull the latest code and replace the installed wonka command with it
	git pull --ff-only
	$(MAKE) reinstall

test: test-shell ## Run the test suite: the shell specs, then pytest
	uv run pytest -n auto

test-shell: ## Run only the ShellSpec specs of install.sh
	@command -v shellspec > /dev/null || { echo "shellspec not found; CONTRIBUTING.md says how to install it" >&2; exit 1; }
	shellspec

test-slow: ## Run the timing tests the suite leaves out
	uv run pytest -m slow

lint: ## Check types with pyright, then run the pre-commit hooks on every file, fixing what they can
	uv run pyright
	@# --no-sync: the fixers open files read-write, which in an overlay, as in
	@# `wonka sandbox` without --write, makes uv rebuild the project offline.
	@# --all-files would skip files not yet added to git, such as an agent's new ones.
	git ls-files -z --cached --others --exclude-standard | xargs -0 uv run --no-sync pre-commit run --files

docs: ## Build the documentation site into site/, failing on broken links
	uv run zensical build --clean --strict

docs-serve: ## Preview the documentation site locally
	uv run zensical serve --dev-addr $(DOCS_ADDR)

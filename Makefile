.DEFAULT_GOAL := help

.PHONY: help install reinstall update test test-slow lint docs docs-serve

help: ## Show the available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "%-12s %s\n", $$1, $$2}'

install: ## Install missing dependencies and the wonka command, then run wonka setup
	./install.sh

reinstall: ## Replace the installed wonka command with the checkout's current code
	uv tool install --force --reinstall .
	@# Rewrite the login shell's installed Tab completion if it is stale.
	@case "$$(basename "$${SHELL:-}")" in bash | zsh | fish) \
		"$$(uv tool dir --bin)/wonka" completion "$$(basename "$$SHELL")" --refresh ;; \
	esac

update: ## Pull the latest code and replace the installed wonka command with it
	git pull --ff-only
	$(MAKE) reinstall

test: ## Run the test suite
	uv run pytest -n auto

test-slow: ## Run the timing tests the suite leaves out
	uv run pytest -m slow

lint: ## Check the code with Ruff and its types with pyright, without changing it
	uv run ruff check src/ tests/
	uv run ruff format --check src/ tests/
	uv run pyright

docs: ## Build the documentation site into site/, failing on broken links
	uv run zensical build --clean --strict

docs-serve: ## Preview the documentation site locally
	uv run zensical serve

.DEFAULT_GOAL := help
.PHONY: help install reinstall test lint

help: ## Show the available targets
	@grep -E '^[a-z]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "%-10s %s\n", $$1, $$2}'

install: ## Install the wonka command for your user and create .env if missing
	uv tool install .
	@test -f .env || (cp .env.example .env && echo "Created .env from .env.example; add your keys to it.")

reinstall: ## Replace the installed wonka command with the checkout's current code
	uv tool install --force --reinstall .

test: ## Run the test suite
	uv run pytest

lint: ## Check the code with Ruff without changing it
	uv run ruff check src/ tests/
	uv run ruff format --check src/ tests/

.DEFAULT_GOAL := help
.PHONY: help install reinstall update test lint tf-check docs docs-serve

help: ## Show the available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "%-10s %s\n", $$1, $$2}'

install: ## Install missing dependencies and the wonka command, and create .env if missing
	./install.sh

reinstall: ## Replace the installed wonka command with the checkout's current code
	uv tool install --force --reinstall .

update: ## Pull the latest code and replace the installed wonka command with it
	git pull --ff-only
	$(MAKE) reinstall

test: ## Run the test suite
	uv run pytest -n auto

lint: ## Check the code with Ruff and its types with pyright, without changing it
	uv run ruff check src/ tests/
	uv run ruff format --check src/ tests/
	uv run pyright

tf-check: ## Check the Terraform files without needing AWS credentials
	terraform -chdir=terraform fmt -check
	terraform -chdir=terraform init -backend=false
	terraform -chdir=terraform validate

docs: ## Build the documentation site into site/, failing on broken links
	uvx zensical build --clean --strict

docs-serve: ## Preview the documentation site locally
	uvx zensical serve

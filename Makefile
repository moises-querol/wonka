.DEFAULT_GOAL := help
# The sandbox image has it installed, and no network for uvx to fetch it.
ZENSICAL := $(shell command -v zensical || echo uvx zensical)

.PHONY: help install reinstall update test lint tf-check docs docs-serve image-python push-python

help: ## Show the available targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "%-12s %s\n", $$1, $$2}'

install: ## Install missing dependencies and the wonka command, then run wonka setup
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
	$(ZENSICAL) build --clean --strict

docs-serve: ## Preview the documentation site locally
	$(ZENSICAL) serve

image-python: ## Build the image that runs Python repositories' code with Podman
	podman build -t wonka-python -f dockerfiles/python.Dockerfile dockerfiles

push-python: image-python ## Build the Python image and push it to GHCR, once logged in with podman login ghcr.io
	podman tag localhost/wonka-python ghcr.io/moises-querol/wonka-python:3.12
	podman push ghcr.io/moises-querol/wonka-python:3.12

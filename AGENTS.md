# Setup
uv sync

# Commands
uv run pytest
uv run pytest tests/unit/test_file.py
uv run ruff check src/

# Code style
- Python: PEP 8 with type hints.
- Place all imports at the top of their module; do not import inside functions
  or other runtime scopes.
- Format with Ruff.
- Add meaningful tests for new features.

# Documentation
- Update `README.md` when a user-facing command, setup step, configuration
  option, or workflow changes.
- Update `hld.md` when the architecture, file layout, agent capabilities, or
  security boundaries change.
- Keep command examples accurate and runnable.

# Security
- Never commit .env files
- Store secrets in environment variables
- Do not install dependencies or modify environment configuration while
  implementing a plan.

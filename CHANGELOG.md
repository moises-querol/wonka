# Changelog

All notable changes to Wonka are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0]

The first release, published to PyPI as `wonka-factory`.

### Added

- `plan` and `apply` turn one GitHub issue into a reviewed, tested pull
  request, and follow up on its review comments, failed checks, and conflicts.
- `work` takes the next action on every issue labelled `wonka`, on several
  issues at once, and `serve` acts on GitHub webhook deliveries as they arrive.
- `setup`, `doctor`, `status`, `clean`, and `sandbox` configure, check, inspect,
  and tidy an installation.
- Python, Go, and Node repositories without setup; the repository's code,
  installs, and tests run in a disposable Podman container.
- Models from Anthropic, OpenAI, Google Gemini, Moonshot AI, DeepSeek, Qwen
  Cloud, Z.ai, Xiaomi MiMo, OpenRouter, and Ollama, with a model per role.
- Lessons learned from review, a daily token budget per repository, optional
  merging of small pull requests, and the read check.
- The `open-issue` and `plan-to-issues` agent skills for other agents.
- A security policy, a code of conduct, this changelog, and a documentation
  site at https://moises-querol.github.io/wonka/.

[Unreleased]: https://github.com/moises-querol/wonka/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/moises-querol/wonka/releases/tag/v0.1.0

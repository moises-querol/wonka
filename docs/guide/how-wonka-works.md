# How Wonka works

Wonka plans an issue, implements the plan, tests and reviews its own work, and
opens a pull request. Every call works out what to do next from the code host
and its own records, so you can stop and run a command again at any time.

## Plans, runs, rounds, and steps

- **Plan**: what Wonka will do for an issue, with the acceptance
  criteria its work is reviewed against.
- **Run**: one call of `apply` that changes the work, such as carrying out the
  plan or addressing review comments. A run is made of rounds.
- **Round**: one try at the plan. The implementation agent changes the code,
  the full test suite runs, and the review agent checks each acceptance
  criterion. A round whose tests or review fail starts the next one, up to
  `[apply]` `max_rounds`. A run that changed no file keeps the review that
  already passed the same plan, and reviews only what a rebase brought.
- **Step**: the unit of an agent's work inside its own conversation. Each model
  decision is a step, and so is running the tool calls it asked for. An agent
  may take up to its role's `[max_agent_steps]`, within `[apply]`
  `agent_timeout_seconds`.
- **Action**: what `work` or `serve` does next for an issue: plan it, carry
  out its plan, follow up on its pull request, or wait.

## The repository's guidelines

Wonka follows the repository's guidelines:

- `AGENTS.md`, `CLAUDE.md`, and `CONTRIBUTING.md`, at the root, in `.github/`,
  or in `docs/`;
- `.github/copilot-instructions.md`.

Every agent gets the guidelines and an index of the
[skills](#the-repositorys-skills), up to 20,000 characters in all; the section
says when it is cut.

- Plans, code, and documentation follow their rules, and the review checks
  every change against them.
- The agents run the checks they name, such as `make lint`.
- Commit messages and pull request titles follow their format, else
  Conventional Commits, and end with the issue number, such as `(#42)`.
- A guideline that is a link, or sits under a linked folder, is left out.

## The repository's skills

Wonka also uses the repository's Agent Skills (<https://agentskills.io>): each
folder under `.agents/skills/` or `.claude/skills/` with a `SKILL.md` whose
`name` is the folder's and that has a `description`.

- The index every agent gets holds each skill's name and description. An agent
  reads a skill's `SKILL.md` and files when its task needs them.
- A `SKILL.md` that is a link, or sits under a linked folder, is left out.
- When both folders hold a skill, its `.agents/skills/` copy wins.
- A skill's `allowed-tools` lets agents run what its `Bash(<command>)` entries
  name, and with `Bash(<prefix>:*)`, any command that starts with the prefix's
  words. Its other entries, such as `Read`, are ignored.
- No configuration turns skills off: they are trusted as much as the
  `AGENTS.md`.

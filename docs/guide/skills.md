# Skills for your own agents

Wonka ships agent skills in the open Agent Skills format
(<https://agentskills.io>), so the coding agent you use beside it, such as
Claude Code, Codex, Gemini CLI, or Kimi Code CLI, can do the same jobs. They
need neither Wonka nor its Python packages; `manage-wonka` and
`review-wonka-pr` read more when they can reach a `wonka` command.

Your agent works beside Wonka and is not the model Wonka runs. Wonka calls its
own models through a [provider](configuration.md#providers), and never through
your agent or its subscription.

Each skill ends its report with a suggested next step, and sums up several
issues, pull requests or criteria in a table. It only suggests the step.

| Skill | What it does |
| --- | --- |
| `manage-wonka` | Hands issues or a whole milestone to Wonka, steers them with `/wonka` commands, and lists Wonka's pull requests waiting for review and what waits for you, across repositories; it posts nothing until you approve |
| `new-project` | Creates a repository for Wonka in an organization where you may create repositories and Wonka's GitHub App is installed, with `AGENTS.md`, `CONTRIBUTING.md`, a `Makefile`, CI, the `wonka` and `question` labels and the first milestone's dependencies, then hands over to `plan-to-issues`; it creates nothing until you approve |
| `open-issue` | Opens a GitHub issue labelled `bug` or `question` for a problem to look at later, following the repository's issue template, after checking for an open duplicate |
| `plan-to-issues` | Turns a project idea into `docs/architecture.md` and GitHub issues grouped into milestones, each an MVP that works end to end, with "blocked by" links so Wonka can work independent issues in parallel; for a product with a visual surface it plans the look and feel from the first milestone; it shows the plan and creates nothing until you approve |
| `review-wonka-pr` | Reviews one of Wonka's pull requests against its issue's acceptance criteria, flags changes nothing asked for and criteria nothing addresses, then approves it, requests changes, has Wonka replan it, or squash-merges it when every merge condition holds; it posts nothing until you approve |

## Install the skills

Install them with the command in the README, which downloads them with `curl`
and `tar`, or from a clone of Wonka with `sh skills/install.sh`.

- **Where.** By default into `~/.agents/skills`, the folder Codex, Gemini CLI,
  and other agents share, and `~/.claude/skills` for Claude Code. Give
  `--target <folder>` once per folder to choose others, such as a project's
  `.claude/skills`; when piped, pass options after `sh -s --`.
- **Which version.** A download takes the `main` branch; `--ref <tag>` takes
  a release instead.
- **Updates.** Run the same command again. It replaces only the skills it
  installed, which carry a `.installed-by-wonka` file, leaves any other folder
  of the same name alone, and removes the skills Wonka no longer ships.
- **Agents without a skills folder,** such as a chat app, take a skill as an
  upload: zip its folder under `skills/` and upload that.
- **Remove one** by deleting its folder.

## What the skills run

The skills run `gh` for GitHub, with your own login. Besides that:

- `plan-to-issues` runs `python3`, standard library only;
- `new-project` runs `git` and the new project's own tools, such as `uv` for
  Python;
- `manage-wonka` runs the `wonka` command below when there is one;
- `review-wonka-pr` runs that command's `status <issue>` when there is one,
  and `jq` or `python3` to read it.

An agent that cannot run commands gives you the finished text, and for
`open-issue` a link to open it yourself.

## Manage Wonka from your agent

With `manage-wonka`, ask your agent to run Wonka for you instead of
labelling and commenting on GitHub yourself.

- **Setup.** Install the skills as above and log `gh` in with your own
  account (`gh auth login`). The skill posts as you, so its `/wonka`
  commands count only if you may command, as [Commands](run-for-your-team.md#commands) says.
- **Wonka's data.** Set `WONKA_COMMAND` to the command that runs Wonka with
  its own config, in the environment your agent starts from:
  - a local checkout: `export WONKA_COMMAND='cd ~/wonka && uv run wonka'`;
  - a team server: `export WONKA_COMMAND='ssh wonka-host wonka'`.
- **Without it,** the skill uses `wonka` when it is on `PATH`. That `wonka`
  reads the `.env` of the folder your agent runs in, so it may reach another
  workspace; the skill warns when its `wonka status` misses issues GitHub
  shows Wonka working on.
- **With neither,** everything below still works from `gh` alone, except
  the estimate, logs and lessons, and the skill says so.
- **Estimates.** The skill estimates a milestone itself, from
  `status --history` and the issues and "blocked by" links `gh` reads; Wonka
  makes no model call for it.
- **Reads only.** Through the command it runs only `status`, with
  `--json`, `--history`, `--lessons` or an issue, `usage`, and `doctor`; it
  never starts `work` or `serve`, edits config or lessons, merges, or approves.

### Prompts to try

Prompts for Claude Code, and what the skill does with each:

| Prompt | What it does |
| --- | --- |
| "Give acme/shop#42 to Wonka" | Checks the issue is open, unlabelled and asks for one focused change, then asks before adding the `wonka` label |
| "Hand the M2 milestone of acme/shop to Wonka" | Shows the milestone's estimate, the issues it would label and the ones it skips with why, then asks before labelling |
| "Wonka's plan for #42 misses the API docs; replan it" | Writes `/wonka plan` with guidance from what you said, shows the comment, and posts it once you approve; later it checks for Wonka's 👍 or refusal |
| "Cancel Wonka's work on #42", "Have Wonka retry #42" | Shows a `/wonka cancel` or `/wonka apply` comment, and posts it once you approve |
| "Which of Wonka's pull requests wait for my review in acme/shop and acme/api?" | Lists them with issue, size label, draft state, checks, mergeability, review state and age, the ones ready for review first |
| "What waits for me from Wonka?" | Lists stuck issues with their reason, work that stopped unfinished, open questions Wonka filed, broken base branches, and repositories where Wonka may have stopped |
| "Answer Wonka's question in #57: keep the old endpoint" | Shows the answer as a comment, and posts it once you approve |

Every label and comment waits for your approval; reading never does.

## Review Wonka's pull requests

With `review-wonka-pr`, ask your agent to review one of Wonka's pull
requests, and to approve, change, replan or merge it, instead of opening
GitHub. It sets up as "Manage Wonka from your agent" says, and posts as you.

- **What it reads.** The pull request's issue, size label, checks and
  mergeability; the unmet items of Wonka's unfinished notice; the
  `## For a person` steps; and the diff. It checks out nothing and runs no
  tests.
- **Where the criteria come from.** With `WONKA_COMMAND` set, or `wonka` on
  `PATH`, from the plan in the issue's log, `wonka status <issue>`, with
  any amendments people's comments made; otherwise from the issue body's
  `## Acceptance criteria`. The summary says which.
- **What it flags.** Changes no criterion asks for, criteria no change
  addresses, and changed files outside the scope the issue names.
- **Your own pull requests.** When Wonka runs with your login, GitHub lets
  you neither approve nor request changes on its pull requests; the skill
  says so, and offers a comment review instead.
- **Whose reviews count.** Wonka follows up only on reviews from the roles in
  `[github]` `trusted_associations`.

### When it refuses to merge

It merges one pull request per approval, by squash, at the commit it
reviewed, or adds it to the merge queue when the base branch requires one.
It refuses, and names the condition, when:

- the pull request is a draft;
- a check failed or is still pending; with none reported, it waits when the
  base branch has workflows, and asks you otherwise;
- GitHub reports it not mergeable, or a branch protection rule blocks it;
- a reviewer's latest review asks for changes;
- a `## For a person` step is left that you have not confirmed done.

### Prompts to try

| Prompt | What it does |
| --- | --- |
| "Review Wonka's next pull request in acme/shop" | Takes the oldest of Wonka's pull requests ready for review, and shows its summary: each criterion with the changes that address it, what is unmet, the steps left to you, and the flags |
| "Review https://github.com/acme/shop/pull/57" | Shows the same summary for that pull request, and refuses one Wonka did not open |
| "Request changes on #57: keep the old endpoint, and test the empty cart" | Writes a review that requests changes with your comments on the lines they concern, shows it, and posts it once you approve |
| "Wonka went the wrong way on #57; replan it to reuse the cart service" | Writes `/wonka plan` with guidance from what you said, shows the comment, and posts it in the pull request's conversation once you approve |
| "Approve and merge #57" | Approves it, then checks every merge condition again; shows the merge and squash-merges it once you approve, or names the condition that fails |

Every review, comment and merge waits for your approval; reading never does.

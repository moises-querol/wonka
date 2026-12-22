# When something goes wrong

Run `wonka doctor` on the issue or repository first. An unfinished issue's
clone is in its workspace folder, and `wonka status <issue-url>` prints its log.

## a. The tests fail before any change, or pytest is missing

Nothing changed. Fix the base branch and run `apply` again. A type check that
fails before any change has the same fix, or a `typecheck` script in the
folder's `package.json` that checks it; the guide's toolchain section says
which command runs.

A repository that does not use uv needs a committed `uv.lock` that includes
pytest. For one with a `requirements.txt`:

```bash
uv init --bare
uv add -r requirements.txt
uv add --dev pytest
git add pyproject.toml uv.lock
```

## b. The rounds ran out

The error names the failing tests or criteria; nothing was pushed and the
changes stay in the clone. Then either:

- run `apply` again for `max_rounds` more rounds;
- edit the plan with `wonka plan --edit <issue-url>` to clarify what keeps
  failing;
- or fix the code in the clone without committing and run `apply` to continue
  from it.

`work` resumes the issue once at its next call; when that run does not finish
either, it publishes the work as a draft and stops, as the user guide says.

## c. A round changed no file, or the same failure came back

Wonka stops early when a round changes no file, when one criterion is unmet in
three rounds of a run, or when a failed round tries again to change a workflow
file. More rounds would most likely fail the same way, often on something its
tools may not do. It pushes the work and opens a draft pull request that lists what still fails,
and the command exits 1. Once a run, the first round that changes no file gets
one more round first: told that it changed nothing, or, when it ran out of steps while
still reading, starting from what it found.

Comment on the pull request to have Wonka try again, edit the plan, or finish
the work yourself and push it, which Wonka then checks again. It stays a draft
until a later run or that check finds the work finished, or you mark it ready.

## d. The branch conflicts with the base branch

Wonka resolves conflicts one commit at a time, or all at once for a merge,
with up to `max_rounds` attempts each. When it cannot, it undoes the rebase or
merge and pushes nothing.

Run `apply` again, or resolve it in the clone, push, and then run `apply`:

```bash
cd ~/.wonka/workspace/<owner>/<repository>/<number>/repo
git rebase origin/HEAD   # origin/<base_branch> when it is set
# fix the conflicting files, then
git add <files>
git rebase --continue
git push --force-with-lease
```

With `branch_update = "merge"`, merge instead:

```bash
git merge origin/HEAD   # origin/<base_branch> when it is set
# fix the conflicting files, then
git add <files>
git commit --no-edit
git push
```

Pushing needs git credentials, for example after `gh auth setup-git`. Finish
the rebase first: Wonka aborts one in progress.

## e. A command needs two toolchains

A command the guidelines name runs in one toolchain's image, as the guide
says under toolchains, so a `make` target that runs both `uv` and `npm`
fails in either. Split it into one target per toolchain, and keep one that
runs both for people:

```make
web-generate: api-schema web-types
api-schema:  # Python only
	uv run python -m app.openapi web/src/api/openapi.json
web-types:  # Node only
	cd web && npm run generate
```

Name the two targets in the guidelines. The agent then runs each with the
folder of its toolchain. Have a command write its output file itself: agents
run no shell, so a `>` redirect does not work.

## f. An agent ran out of steps

Raise its role's limit in `[max_agent_steps]`, such as `plan = 80`, and run
the command again.

## g. An agent ran out of time

An agent stops at `[apply]` `agent_timeout_seconds`, even in the middle of an
answer, and ends as at its step limit. Most often the model was thinking
slowly or the provider was slow. Run the command again, try another model for
the role, or raise the limit.

## h. An agent's answer was cut off

The model wrote up to its profile's `max_output_tokens` without finishing,
most often because it fell into repeating itself. Wonka uses nothing from
that answer: no tool call in it runs, and no plan or report is kept. Run the
command again. If it keeps happening, give the profile some thinking, such as
`reasoning_effort = "low"`, or, when a whole answer needs more room, a larger
`max_output_tokens`.

## i. The call was interrupted, or the provider failed or timed out

Ctrl+C stops any command with exit code 130. Run the same command again; it
continues from the log, and pushes and opens the pull request if that had not
happened yet. An interrupted run does not count as one that did not finish,
and Wonka posts nothing about it.

## j. The pull request was closed without merging

`apply` prints this and exits 0:

```text
Pull request closed without merging: <url>. Reopen it on GitHub to continue the work, or run `wonka clean --purge` and delete the branch to start over.
```

Reopen it on GitHub and run `apply` to continue the same work, or run
`wonka clean --purge`, delete the branch, and run `plan` to start over.

## k. Containers fail under gVisor

With `[sandbox]` `runtime = "runsc"`, rootless Podman may fail to start a
container because gVisor cannot manage its cgroups. Tell Podman to run
`runsc` without them, in `~/.config/containers/containers.conf`:

```toml
[engine.runtimes_flags]
runsc = ["ignore-cgroups"]
```

Check that a container starts, then run `wonka doctor`:

```bash
podman run --rm --runtime=runsc alpine echo "Sandbox works"
```

## l. Does Wonka keep my code or my team's data?

Not for long. By default Wonka deletes an issue's clone when the issue
finishes and forgets its log and plan 30 days later. Set `record_days = 0` and
`lessons = false` in `[retention]` to keep only its history, the tokens and
times `wonka status --history` prints, once an issue finishes. The
user guide's "Data Wonka keeps" section lists what Wonka keeps, where, and for
how long.

## m. Report a problem

Open a bug report with the issue's log and plan, from `wonka status <issue-url>`
and `wonka plan --edit <issue-url>`, while `[retention]` still keeps them. Secrets in command output are removed on a
best effort, but both hold plan text, issue titles, file names, and test output, so read them first.
If they are private, say so in the report without attaching them, and a
maintainer will arrange another way to send them.

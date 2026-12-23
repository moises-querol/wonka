# Track the work

## Watch a run

`plan`, `apply`, and `work` print what they are working on:

```text
10:02:14 Started round 1 because of the plan
10:02:14 Started implementing the changes
10:02:14 Started the implementation agent with a limit of 20 steps
10:03:02 Started running the tests
10:03:02 Started reviewing the changes
```

The `limit of 20 steps` applies to round 1's implementation agent, not to the
whole run.

Add `--debug` for the full log: every `git`, `gh`, and `podman` command, tool call, test
result, review verdict, and commit.

### The issue's log

Follow a run in the issue's log as it is written. `wonka status <issue>`
prints it as JSON, with no `version`: the database's schema revision says
which shape it has. A field with no value is left out:

```bash
wonka status acme/widgets#42 | jq '{status, updated_at}'
```

- `status` is the current phase, such as `implementing`, `testing`, or
  `reviewing`.
- `updated_at` is when the issue last made progress: a run, a change of
  status, or its pull request marked ready. A call that finds nothing to do
  leaves it as it was.
- `runs` holds every round, test result, review verdict, and lesson.
- `tool_calls`, on each agent's entry, lists what the agent asked for. `turn` is
  the turn that asked, numbered from 1 each time the agent starts, so a review
  that runs again repeats numbers. `error: true` means the tool refused or
  failed. A command that exits non-zero is not an error here: its exit code is
  in `code_steps`.
- `last_step` is where the last call got to. It ends on the issue's status, such
  as `pr_open`, or with an `error` on the phase the call stopped in, including
  those before a run starts, such as `clone`, `install`, and `baseline`. No
  `finished_at` means it is still running or the process died in it.
- `code_steps` holds every process that ran the repository's code, on this
  machine or in the sandbox: the dependency install, the tests, and the agents'
  commands, with the exit code, whether it timed out, and any failure's output.
  The database keeps them in a table of their own, which
  `wonka status <issue>` adds to the log it prints.

## Token usage

### Tokens in the log

The log records the tokens of every model request, by model, as the
provider reported them:

- `usage` in each `planning` entry, for a plan call;
- in each run, the `usage` of every round, review, refactor, and rebase
  attempt, plus `model_calls` for single calls such as commit messages.

`input_tokens` includes the tokens read from and written to the provider's
prompt cache (`input_token_details.cache_read` and `cache_creation`), and
`output_tokens` includes reasoning tokens. Add them up with:

```bash
wonka status <owner>/<repository>#<number> \
  | jq '[.. | objects | select(has("input_tokens"))]
    | {input_tokens: (map(.input_tokens) | add), output_tokens: (map(.output_tokens) | add)}'
```

### Each model request

Each agent also records `requests`, one entry per model request, in order:

```json
"requests": [
  {"input": 12000, "output": 800, "cache_write": 11000, "seconds": 9.4},
  {"failed": "ModelTimeoutError", "seconds": 300.0}
],
"retries": 2
```

- `input`, `output`, `cache_read`, and `cache_write` are the request's tokens;
  a kind it had none of is left out. As in `usage`, `input` includes the
  tokens read from and written to the cache.
- `failed` names the error that ended a request. Providers report most usage
  at the end of an answer, so a failed request's tokens are not known, and
  `usage` may count fewer tokens than you paid for.
- `retries` counts the requests tried again because the provider failed, and
  is left out at zero. A retried request is one entry.
- A round cut short by its limits writes its report with one more call, which
  counts in the round's `usage` but has no entry.

### Tokens by issue

`wonka status` shows the totals for each issue, split by how providers bill
them:

- `INPUT`: input tokens not read from or written to the cache;
- `CACHE READ` and `CACHE WRITE`: input tokens read from and written to it;
- `OUTPUT`: output tokens.

Its last line says when the last `wonka work` pass finished. A pass also counts
when it found no issue, was paused, or had an issue fail; one that an error
stopped, such as a rejected API key, does not, and neither do the steps of
`serve`.

`status` reads only the database, so it works offline. It knows a pull request
was merged or closed once Wonka has recorded it: at once with `serve`'s webhook,
else on the next `work` pass or `clean`. Until then it lists the issue with its
last status, such as `pr_open`.

### Status as JSON

`wonka status --json` prints the same as a JSON object, for scripts that
compare issues or models: `last_pass`, the UTC time of that pass or null
before the first, and `issues`; `--all` adds finished ones as for the table.
Each issue holds:

- `issue` (`<owner>/<repository>#<number>`), `status`, `pull_request` (its
  URL or null), and `updated_at`;
- `tokens`: the exact `input`, `cache_read`, `cache_write`, and `output`
  counts behind the table's columns;
- `seconds`: the time the plan calls and runs that finished took; a run still
  going adds nothing yet;
- `runs`, `rounds` (in every run), and `steps` (the model requests of every
  agent);
- `criteria`: `met` and `total` of the latest review, or null before one;
- `profiles`: the settings profiles the issue's calls ran with.

An issue whose log is missing or unreadable has only `issue` and an `error`
saying why.

```bash
wonka status --all --json | jq '.issues[] | {issue, status, seconds, tokens}'
```

`wonka clean` keeps the logs for `[retention]` `record_days`, so both work
after merging.

### Tokens by day, model, or role

`wonka usage` shows what the model calls for each repository used today, in
UTC: their requests and tokens by kind, and how much of the daily limit is
left.

```bash
wonka usage --by model --days 7
```

- `--by` adds the usage up by `day` (the default), `hour`, `model`, `role`, or
  `issue`.
- `--days <n>` shows the last `n` UTC days, today included.
- `INPUT` leaves out the tokens read from and written to the provider's cache,
  and `CACHE HIT` is the share of all input read from it. `OUTPUT` includes
  `THINKING`.
- `--json` prints the exact counts for scripts: `usage`, one object per row,
  with the failed requests and seconds too, and `today`, one per repository,
  with its `tokens`, `limit`, `left`, and `resets_at`.
- A running step's usage is added at its round boundaries, so the totals can
  lag behind it.
- The usage is kept per hour, issue, role, model, and effort after the issue's
  log is deleted. It holds no prices.

A token budget counts every kind of token, `CACHE READ` included, since
providers bill them all. When a daily budget stops
a run, the issue's status comment shows the tokens counted for it.

## History of finished issues

`wonka status --history <owner>/<repository>` prints, as JSON, what each of
the repository's finished issues took, for estimating the next ones; the
manage-wonka skill estimates a milestone from it:

```bash
wonka status --history acme/widgets | jq '.issues[] | {number, size, outcome}'
```

- `workers` is the `[serve] workers` setting: how many issues Wonka works on
  at once.
- `issues` holds one object per finished issue, by number, issues whose log
  `clean` deleted included:
  - `number`, and `outcome`: `merged` or `closed`;
  - `size`, the plan's `## Category` size, and `measured_size`, the size its
    pull request [measured](pull-requests.md#how-a-change-is-measured), each null when
    unknown;
  - `kind`, the toolchains its runs used;
  - `tokens`: the `total`, and `by_model`, by the model label the log names;
  - `seconds`: `working`, Wonka's own time on it, and `elapsed`, from
    Wonka's first start to the merge or close, null when either is unknown;
  - `runs`, `review_rounds`, `pull_request`, and the times `issue_opened_at`,
    `started_at`, `pull_request_opened_at`, and `ended_at`.
- The history is written as the pull request's merge or close is recorded,
  by `serve`, `work`, `apply`, or `clean`.

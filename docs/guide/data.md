# Data Wonka keeps

Wonka keeps a finished issue's code no longer than it needs it, and its
records for a bounded time. An issue is finished once its pull request was
merged or closed.

## What is kept, and for how long

| Data | Where | Deleted |
| --- | --- | --- |
| Clones of target repositories: code, history, commit authors' names and emails | `<workspace>/<owner>/<repository>/<number>/` | When the step that finishes the issue ends, or `clone_days` after it finished |
| Issue logs (URL, title, runs, CI and test failure tails, addressed comment ids) and plans | `wonka.db` | `record_days` after the issue last made progress |
| History of finished issues: tokens per model, sizes, runs, and times, which `wonka status --history` reads | `wonka.db` | Never; written as the pull request's merge or close is recorded |
| Usage of model calls: requests, seconds, and tokens per hour, issue number, role, model, and effort, which `wonka usage` reads | `wonka.db` | Never |
| Active lessons, with the issue each was learned on | `wonka.db` | Kept while `lessons = true`; all of them by the next `clean` once it is `false` |
| Archived lessons, which a compilation replaced | `wonka.db` | `record_days` after they were archived |
| Shared package caches: `.uv-cache`, `.go-cache`, `.npm-cache`, `.cargo-cache` | `<workspace>/<owner>/<repository>/` of the repository whose code the issue runs | With that repository's last issue folder, once no issue runs its code |
| Go build cache of one issue: `.go-build` | `<workspace>/<owner>/<repository>/<number>/` | With the issue's folder |
| Webhook payloads, with issue and comment bodies and logins | `serve_deliveries/pending/` | When the delivery's steps finish; only ids are kept |
| Copies of the database from before a schema change | `wonka.db.v<N>.backup` | `record_days` after they were made |

## Choose how long

The [`[retention]` settings](configuration.md#retention) set how long; each key the config file
sets replaces only that key of the defaults Wonka ships. To keep three days of
clones and a year of records:

```toml
[retention]
clone_days = 3
record_days = 365
```

For **zero retention**, which keeps nothing once an issue finishes:

```toml
[retention]
record_days = 0
lessons = false
```

## When data is deleted

- The step that finishes an issue is the `work`, `serve`, or `apply` call
  that finds or makes its pull request merged or closed. It learns from a
  merged pull request's unfinished work before the clone goes.
- A folder that cannot be deleted is logged and left to the next `clean`.
- A clone goes with its records at the latest.
- An unfinished issue, and an issue a running step holds, are never expired.
- With `record_days = 0`, an issue whose pull request was closed without
  merging and still has the `wonka` label is planned again from scratch on the
  next pass; take the label off to stop it.
- `wonka doctor` reports the retention in force, such as `clones deleted when
  an issue finishes, records kept 30 days, lessons kept` or `zero retention`.

`wonka clean` deletes what is due: the clones and records of finished issues,
lessons as above, database copies older than `record_days`, and the caches of a
repository with no issue folder left. With `--purge`, every finished issue's
folder and records are due at once, and every database copy goes.

A `work` pass cleans up once a day, so records expire within a day of their
limit.

## What model providers keep

What the model providers keep of the requests Wonka sends is set by the
operator's agreement with each provider, not by Wonka.

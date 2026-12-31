# Host Wonka

## On a server

The repository's `deploy/` folder holds three systemd units:

| Unit | Does |
| --- | --- |
| `wonka-serve.service` | Runs `wonka serve` and restarts it when it fails |
| `wonka-work.timer` | Starts `wonka-work.service`, one `wonka work` pass, every 10 minutes |

- systemd never starts a pass while the last one runs, so the timer needs no
  `flock`.
- No unit runs `wonka clean`: a `work` pass cleans up once a day, as
  [Clean up](workspace.md#clean-up) says.
- They are user units, not system ones, because the sandbox is rootless Podman
  run as the user Wonka works as.
- They run `~/.local/bin/wonka` from that user's home folder and set no paths,
  so Wonka reads `~/.wonka/config.toml`, `~/.wonka/.env`, and
  `~/.wonka/workspace`, as it does by default.

### Install the units

On a Debian or Ubuntu host:

1. Create a dedicated user and install git, the GitHub CLI, and the
   sandbox's packages (see [Safety](safety.md)):

   ```bash
   sudo adduser --disabled-password --gecos "" wonka
   sudo apt-get install git gh podman passt
   sudo loginctl enable-linger wonka
   ```

   Lingering starts the user's systemd instance at boot and keeps it running
   without a login session.
2. Open a shell as that user, point it at the user's systemd instance, which
   `sudo` does not do by itself, and run the installer. It finds the packages
   from step 1, which that user cannot install without `sudo`, installs uv
   and Wonka, and runs `wonka setup`, whose last part installs the units and
   starts them:

   ```bash
   sudo -iu wonka
   export XDG_RUNTIME_DIR=/run/user/$(id -u)
   curl -fsSL https://raw.githubusercontent.com/moises-querol/wonka/main/install.sh | bash
   ```

   Add `WONKA_WEBHOOK_SECRET` to `~/.wonka/.env` for `serve`, as
   [Act on webhooks](#act-on-webhooks) says. The timer runs `wonka work`
   without a repository, so set `[github]` `repositories` or `org`, as
   [Which repositories](run-for-your-team.md#which-repositories) says. After either change, run
   `wonka setup` again to choose `serve` or the timer.
3. Check that they run:

   ```bash
   systemctl --user status wonka-serve.service wonka-work.timer
   curl -i http://127.0.0.1:8080/healthz
   ```

   `serve` answers `GET /healthz` on `[serve]` `address` with `200` and no
   body while it can route deliveries and take actions, and `503` otherwise,
   including while it shuts down,
   so a proxy or a monitor can also tell when to restart it. It needs no
   signature.

### Read the logs

| To see | Run |
| --- | --- |
| The log of `serve` | `journalctl --user -u wonka-serve` |
| The log of `work` | `journalctl --user -u wonka-work` |
| The daily clean-up | `journalctl --user -u wonka-work`, in the lines marked `clean-up` |
| When the next pass runs | `systemctl --user list-timers` |

[Read the log of a pass](#read-the-log-of-a-pass) explains the lines.

### Upgrade on a server

Run the installer again as that user, which upgrades Wonka to the latest
release, then `systemctl --user restart wonka-serve`; the next pass of `work`
runs the new version by itself. Upgrading is safe while Wonka runs, as
[Upgrades and downgrades](workspace.md#upgrades-and-downgrades) describes, but restart
`serve` right after anyway, so it runs the new version at once.

When `wonka doctor` warns that a unit is not as the new version ships it,
`wonka setup` replaces it. Keep changes of your own in
`systemctl --user edit <unit>`, which setup never touches.

## In a container

Each release is also published as the image `ghcr.io/moises-querol/wonka`,
tagged with its version and `latest`, an alternative to the installer. It holds
that release of Wonka, with git, `gh`, uv, and the Podman client, and runs
`wonka` as a non-root user. The host needs rootless Podman and `passt`; the
image does not run under Docker.

### How the container reaches the host

The container runs no repository code itself: it starts each sandbox next to
itself through the host user's rootless Podman socket.

- The sandbox mounts each clone at its path on the host, so the container mounts
  the host's `~/.wonka` at that same path and sets `HOME` to match. Wonka reads
  its config file, `.env`, and workspace there as it would on the host.
- `--userns=keep-id` runs it as the host user, so the files it writes stay that
  user's.
- Nothing else of the host's home is mounted, so a `gh auth login` made in the
  container is lost when it exits: keep `GH_TOKEN` in `~/.wonka/.env`, or a
  GitHub App's key file under `~/.wonka`.

**The socket gives the container control of every container of that user.**
Mount it only for the user Wonka works as, such as the dedicated one of
[On a server](#on-a-server), never for a person's own account.

### Keep the database

**The database survives only through the `~/.wonka` mount.** Every command
below has `-v "$HOME/.wonka:$HOME/.wonka"` and `-e HOME="$HOME"`; keep both.

- The database, `~/.wonka/workspace/wonka.db`, is then a file on the host, as
  are the settings, keys, and clones. Removing the container, `--rm`, and
  upgrading the image leave them alone.
- Without the mount, Wonka writes inside the container, and all of it is
  deleted with the container.
- The image declares no volume of its own: each new container would start with
  an empty one, and `--rm` deletes it. A named volume does not work either,
  since the sandboxes need each clone at the same path on the host.
- `setup`, `serve`, `work`, and a Wonka installed on the same host share that
  one database safely. Keep them on the same version.
- To move to another host, stop every Wonka command and copy `~/.wonka`.
- A `[paths]` `workspace` or `database` outside `~/.wonka` needs a mount of its
  own, at the same path, in every command below. For a database in
  `/srv/wonka`, add `-v /srv/wonka:/srv/wonka`. `doctor` fails in a container
  when either path is not on a mount from the host, and names it.

### Run the container

1. As that user, start the Podman socket, and put the GitHub token where the
   container reads it:

   ```bash
   systemctl --user enable --now podman.socket
   mkdir -p ~/.wonka
   echo "GH_TOKEN=<token>" >> ~/.wonka/.env
   chmod 600 ~/.wonka/.env
   ```

2. Set Wonka up and check it from the container:

   ```bash
   podman run --rm -it --userns=keep-id \
     -v "$HOME/.wonka:$HOME/.wonka" -e HOME="$HOME" \
     -v "$XDG_RUNTIME_DIR/podman/podman.sock:/run/podman/podman.sock" \
     -e CONTAINER_HOST=unix:///run/podman/podman.sock \
     ghcr.io/moises-querol/wonka:latest setup
   ```

   Run the same command with `doctor` in place of `setup` to check it again.
3. Run `serve` in the background. `--network=host` lets it listen on
   `[serve]` `address` on the host, `127.0.0.1:8080` by default:

   ```bash
   podman run -d --name wonka-serve --userns=keep-id --network=host \
     -v "$HOME/.wonka:$HOME/.wonka" -e HOME="$HOME" \
     -v "$XDG_RUNTIME_DIR/podman/podman.sock:/run/podman/podman.sock" \
     -e CONTAINER_HOST=unix:///run/podman/podman.sock \
     ghcr.io/moises-querol/wonka:latest serve
   ```

4. Run one pass of `work`, by hand or from a timer or cron in place of
   `~/.local/bin/wonka work`:

   ```bash
   podman run --rm --userns=keep-id \
     -v "$HOME/.wonka:$HOME/.wonka" -e HOME="$HOME" \
     -v "$XDG_RUNTIME_DIR/podman/podman.sock:/run/podman/podman.sock" \
     -e CONTAINER_HOST=unix:///run/podman/podman.sock \
     ghcr.io/moises-querol/wonka:latest work
   ```

On a host with SELinux, add `--security-opt label=disable` to each command so
the container may use the socket and the mounted folder.

Read the logs of `serve` with `podman logs wonka-serve`.

### Upgrade a container

Run `podman pull ghcr.io/moises-querol/wonka:latest`, then
`podman rm -f wonka-serve` and start it again; the next `work` runs the new
image by itself. Upgrading is safe while Wonka runs, as
[Upgrades and downgrades](workspace.md#upgrades-and-downgrades) describes.

## Run from cron

On a host without systemd, run `work` from cron instead. Wrap it in `flock`
so calls do not overlap. Cron starts in your home folder, where no project
`.env` is found, so keep the keys in `~/.wonka/.env`, which is read from any
folder. With `[github]` `repositories` set, one line covers them all:

```cron
*/10 * * * * flock -n /tmp/wonka-work.lock /home/ubuntu/.local/bin/wonka work >> /home/ubuntu/wonka-work.log 2>&1
```

A pass also cleans up once a day, as [Clean up](workspace.md#clean-up) says, so the
clones of finished issues do not fill the disk.

A reboot or a killed call leaves sandbox containers behind; `wonka` clears
them by itself (see [Safety](safety.md)).

`flock` lets one pass run at a time, so an issue labelled while a pass runs
waits for the slowest issue of that pass before the next pass takes it, even
with `--workers` above 1.

## Read the log of a pass

A pass whose output is not a terminal logs what changed, and nothing when
nothing did:

```text
2026-12-19T18:05:01+01:00 INFO acme/widgets#90 Every check passed; marked the pull request ready for review.
2026-12-19T18:05:01+01:00 INFO acme/widgets#90 Waiting for review: https://github.com/acme/widgets/pull/222
```

- `wonka work`, `wonka clean`, and `wonka serve` stamp their own lines with date
  and time, so the crontab needs no `date` before either command.
- The level (`INFO`, `WARNING`, or `ERROR`) and the issue or repository
  follow; a message about neither names none. The other lines of a message
  with several are indented under its first.
- A line of the daily clean-up says `clean-up` between its level and the
  issue or repository; `wonka clean` run by hand leaves it out.
- An `INFO` or `WARNING` message over 200 characters is cut between words and
  put on one line; a link at its end is kept. An `ERROR` is never cut, and
  `--debug` shows every message whole.
- What an issue waits for is logged once, until it changes; `--debug` adds how
  many messages a pass left out.
- `WARNING` is a problem Wonka carries on from, such as a status comment it
  could not edit. It is logged once, like any other message, until it changes.
- `ERROR` is a failure someone may have to act on. It is logged on every pass,
  on stderr; everything else goes to stdout.
- An issue only a person can do gets one line with the start of what to do and
  the issue's link; its status comment lists it all.
- A repository at its daily token budget gets one line, not one per issue.
- `wonka status` shows every issue's state, and when the last pass finished,
  which tells a quiet log from a cron that stopped.

## Act on webhooks

`wonka serve` receives the code host's webhook deliveries and takes the next
action on each issue they concern, the same one `work` takes. A new label, a
review comment, a `/wonka` command, a finished CI run, or a push that makes a
branch conflict is then acted on at once instead of at the next cron tick.

### Set up the webhook

1. Put it behind a reverse proxy or a tunnel that GitHub can reach at a
   fixed HTTPS address, such as Caddy or nginx on a hostname you own, or a
   named Cloudflare Tunnel. A tunnel whose URL changes when it restarts would
   need the webhook updated each time. `serve` listens on `[serve]` `address`
   (`127.0.0.1:8080`) for `POST /webhook` and serves no TLS. The proxy must
   pass on `Content-Length`: a delivery without it is answered 413.
2. Set `WONKA_WEBHOOK_SECRET` in the environment or `.env` to the webhook's
   secret. `serve` will not start without it, and rejects a delivery whose
   signature does not match.
3. In the GitHub App's webhook settings, or a repository's **Settings →
   Webhooks**, set the URL to `https://<your host>/webhook`, the content type
   to `application/json`, the secret, and the events below.

### Events Wonka acts on

| Event | Issue whose next action is taken |
| --- | --- |
| Issues (`labeled` with `[github]` `label`) | That issue |
| Issue comments, on a labelled issue or a sub-issue Wonka filed | That issue |
| Issues (`closed`), on a sub-issue Wonka filed | Its parent, and the sub-issues blocked by it |
| Sub-issues (`sub_issue_added`), for a sub-issue Wonka filed | That sub-issue |
| Issue comments, pull request reviews, and pull request review comments, on a pull request from a branch under `[github]` `branch_prefix` | The issue the branch belongs to |
| Check suites (`completed`), for the head commit of such a pull request | The issue the branch belongs to |
| Statuses (`success`, `failure`, `error`), for such a pull request's branch | The issue the branch belongs to |
| Pull requests (`closed`), from a branch under `[github]` `branch_prefix` | The issue the branch belongs to, alone: its step records the merge or close and the issue's history |
| Pull requests (`synchronize`), a person's push to a branch under `[github]` `branch_prefix` | The issue the branch belongs to, alone: its step checks work that stopped unfinished again |
| Check runs, other pull request actions, and the other check suites and statuses of such a pull request | No action: they only record its checks, review, and mergeability |
| Pushes to the base branch | Every labelled issue with an open pull request, so conflicts are found |
| Check suites (`completed`), for the base branch | No issue: Wonka reads the branch's own latest commit |
| Statuses (`success`, `failure`, `error`), for the base branch | No issue: Wonka reads the branch's own latest commit |

Every other delivery does nothing.

### How a delivery is taken

- A delivery is answered at once, before Wonka asks the code host anything, and
  is routed to its issues afterwards in the order they came. The host's
  delivery log therefore shows a delivery as accepted even when routing it
  fails later; that failure is only in `serve`'s log.
- Before answering, `serve` stores the delivery in the workspace's
  `serve_deliveries/` folder, and keeps it there until the actions it called
  for finish. When `serve` starts, it routes the stored deliveries again, in
  the order they came and before any new one, so a restart or a crash loses
  none, and an action a crash cut short starts again.
- A delivery the code host sends again, with an `X-GitHub-Delivery` id `serve`
  already stored or finished, starts nothing.
- When the code host fails to answer while a delivery is routed, `serve` tries
  again after 2, 4, 8, and 16 seconds, then drops the delivery with a line
  naming its id. A delivery that lacks what routing reads is dropped at once.

### How actions are queued

- Up to `[serve]` `workers` issues (2) are acted on at once, never one issue
  twice at once.
- Deliveries for an issue that is already waiting are merged, so a burst of
  comments starts one action.
- A `/wonka cancel` takes the issue's waiting action off the queue.
- An action on a sub-issue Wonka filed, other than for a comment, is followed
  by one on its parent, so the parent's status comment keeps up.
- A completed check suite or a final commit status on the base branch concerns
  no issue of yours, so it skips the queue: Wonka reads the branch's own latest
  commit and reports what it finds in the `wk-base-broken` marker issue.
- While the model account is out of credit, as described for `work`, an
  action is skipped rather than kept, so the next pass of `work` or the next
  delivery takes it once the account has credit.

### What a delivery records

Before it is routed, a delivery about a pull request of an issue in the database
records that pull request's state:

- **Checks:** passing, failing, or pending, from check runs, check suites, and
  statuses. A passing check never clears a failing one; only a check that starts
  again, or a new push to the branch, does.
- **Review:** approved or changes requested from a submitted review; no review
  once it is dismissed. A comment-only review changes nothing.
- **Mergeability:** clean or conflict from a pull request delivery, and unknown
  after a push until the code host works it out.

Each part keeps when it last changed. Only these values are kept, never the
delivery's text.

### The log of `serve`

`serve` logs one line per delivery, and an action that fails is logged as an
error without stopping the server. Its log has the format of `work`'s, on stdout
but for the errors:

```text
2026-12-19T18:05:01+01:00 INFO Listening on http://127.0.0.1:8080/webhook
2026-12-19T18:07:12+01:00 INFO acme/widgets issue_comment: acme/widgets#90 queued
2026-12-19T18:07:13+01:00 INFO acme/widgets#90 Started run 2 because of comments on the pull request
```

### Stop `serve`

On `SIGTERM` or `SIGINT`, such as `systemctl --user stop wonka-serve`:

- It answers new deliveries and `GET /healthz` with `503`, and starts no new
  action.
- It gives the running ones `[serve]` `shutdown_seconds` (60) to finish before
  it exits. Keep the limit below systemd's `TimeoutStopSec` (90 seconds by
  default), after which systemd kills the service.
- Deliveries not finished stay stored for the next start.

### Keep `work` running too

`work` keeps working unchanged, so keep its timer or cron entry, which may then
run less often, to catch what arrived while `serve` was down. Both take the
issue's lock, so they never work on the same issue at once, even when either
takes several issues at a time.

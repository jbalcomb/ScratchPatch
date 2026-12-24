# Home Runner

A small HTTP service that runs a fixed list of jobs on request, so the
TaskDeck app can start them from anywhere on your tailnet. Its jobs: Discord Capture's, and Flow Maker's
**Bank → Budget** pipeline (bank downloads into the budget service, then the budget sheet).

Pure Python 3.11+ standard library: no dependencies to install.

```
TaskDeck (phone) ──HTTPS over Tailscale──▶ tailscale serve ──▶ Home Runner (127.0.0.1:8765) ──▶ python -m discord_capture ...
```

## Install

```powershell
# Windows: a scheduled task that starts at logon and is restarted within 5 minutes if it dies
powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1
```
```bash
# Linux: a systemd user service (Restart=always)
bash scripts/install-linux.sh
```

**On imustai** it runs from the worktree `~/develai/ScratchPatch-HomeRunner` (branch `home-runner`),
with Flow Maker's venv Python, which has the `rsa` package the budget sheet step needs:

```bash
cd ~/develai/ScratchPatch-HomeRunner/home-runner
PYTHON=~/flow-maker/.venv/bin/python bash scripts/install-linux.sh
```

The script creates the access key, starts the runner, checks that it answers, and runs
`tailscale serve` to publish it on your tailnet at `https://<machine>.<tailnet>.ts.net:8765`, with
a real certificate. It then prints the **Runner URL** and **Runner key** to enter in TaskDeck
(*Home Jobs*, then the tune icon). The first time, Tailscale may ask you to enable HTTPS for the
tailnet; follow its link and rerun. The uninstall scripts remove the service and the
`tailscale serve` entry.

## Safety

* **No arbitrary commands.** A request names a job from [`jobs.toml`](jobs.toml) and supplies
  its parameters. Each parameter must fully match that job's regex, and the command runs without a
  shell. Unknown jobs, unknown parameters and bad values are refused with a 400.
* **Only on this machine, plus your tailnet.** The runner listens on 127.0.0.1. `tailscale serve`
  makes it reachable from your tailnet devices only. Nothing is exposed to the internet.
* **A key as well.** Every endpoint except `/health` needs `Authorization: Bearer <key>`. The
  key lives in `~/.config/home-runner/key`, readable only by you. A wrong key gets a 401 after a
  one-second delay.
* **One job at a time.** Queued runs go in order, so taps from the phone can't stack up into
  parallel Discord captures. Quick jobs (short, read-only lookups) run right away.

## API

| | |
|---|---|
| `GET /health` | `{"ok": true}`, needs no key |
| `GET /jobs` | the jobs and their parameters |
| `GET /runs?limit=20` | recent runs, newest first; `&all=1` includes quick lookups |
| `POST /runs` `{"job": "...", "params": {...}}` | 202 with the queued run, or 200 with a quick job's output (`result` if it printed JSON). `"source": "schedule"` marks a timer's run. 409 if the job is `exclusive` and already queued or running |
| `GET /runs/<id>?tail=40` | one run: status, timing, exit code, the end of its log, and how many runs are `ahead` of it |
| `POST /runs/<id>/cancel` | cancel a queued run, or stop a running one |

A run's status is `queued`, `running`, `succeeded`, `failed`, `cancelled`, or `interrupted`
(the runner stopped while the run was active). History is in `data/runner.sqlite3`, and each
run's output is in `data/runs/<id>.log`.

## Bank → Budget

TaskDeck's **Bank → Budget** job (category Money; pin it from All jobs) has two buttons:

1. **Get bank data** queues `bank-to-budget` with `sheet` = `preview`: Flow Maker downloads every account, stores
   what's new and works out the budget sheet without writing it. The tile follows the run live (what it is doing
   now, how it ended, Cancel), in a notification too, then shows that budget. If a run is already going, it
   follows that one instead of starting a second.
2. **Write to sheet** queues `budget-sheet-write`: the sheet is worked out again from the stored transactions and
   written. It never contacts the bank. It refuses while another run is going, or when a newer bank run has
   finished since the budget on screen.

Opening the tile picks up a run that is going, or shows the last one (`bank-to-budget-last`, without dry runs),
ready to write unless `budget-sheet-last` says it has been. Writing with the Update budget job on the phone
isn't recorded there, so the tile may still offer it; writing twice does no harm.

The live view works for any job that prints lines like `[2/6] Downloading bills (account 1 of 3)`. Home Jobs has
the log. Cancelling a bank run stops the browser's flow on the Chromers laptop as well. A bank run takes a few
minutes and is stopped after 30.

### Every Wednesday at 5:00 AM

On imustai the systemd user timer `bank-to-budget-weekly` starts one bank run each Wednesday at 5:00 AM Eastern,
with `sheet` = `write`. It goes through Home Runner like a tap (same queue, log and live view) and is marked
`"source": "schedule"`; Home Jobs shows it as scheduled. Then one message on CrossMess's `flows` channel says how
it went, so a Wednesday without a message means something is wrong with imustai, CrossMess or the timer itself.

* It starts at most one run and never repeats it: not after a failure, and not for a Wednesday imustai was off.
* If a bank run is already going, or other jobs keep the queue busy for an hour, it doesn't run, and says so.
* The Chromers laptop has to be on, with its daemon running. If it isn't, the run fails and says so.
* The service can't be started by hand, since every start is a real bank sign-in. Use the tile for an extra run.

Pause it:

```bash
systemctl --user disable --now bank-to-budget-weekly.timer
```

Turn it back on:

```bash
systemctl --user enable --now bank-to-budget-weekly.timer
```

When it runs next, and what the last run said:

```bash
systemctl --user list-timers bank-to-budget-weekly.timer
```

```bash
journalctl --user -u bank-to-budget-weekly.service -n 20 --no-pager
```

Install it, or apply a change to the files in `systemd/`:

```bash
cp ~/develai/ScratchPatch-HomeRunner/home-runner/systemd/bank-to-budget-weekly.* ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable bank-to-budget-weekly.timer && systemctl --user restart bank-to-budget-weekly.timer
```

`python -m home_runner scheduled JOB name=value --notify CHANNEL --creds FILE` does this for any job. A job chooses
what the message says by printing lines starting `Summary: `.

## Adding a job

Add a `[jobs.<name>]` table to `jobs.toml` (the format is described at the top of the file) and
restart the runner. To use it from the phone, add a TaskDeck job that calls it. See
`taskdeck/src/taskdeck/jobs/home_runner/`.

## Run it by hand

```bash
cd src
python -m home_runner key                 # show the key (creates it the first time)
python -m home_runner serve               # 127.0.0.1:8765; --port, --jobs, --data, --log-file
```

Tests: `python -m unittest discover -s tests` with `PYTHONPATH=src`.

## Later

* **Schedules in the runner.** It's always on now, so it could run the hourly Discord sync itself,
  and the phone could see and change the schedule. Then the Discord Capture task and cron scripts
  could go.
* **Push notifications** when a long run finishes, instead of checking Home Jobs.

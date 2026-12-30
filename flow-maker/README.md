# Flow Maker

Strings jobs on different machines into one **pipeline** that runs without you, keeps the files each step
handed over, and answers "what automation is there already?" for people and agents alike.
Python 3.11+. Plan and next steps: [PLAN.md](PLAN.md).

```
flow_maker run bofa-to-budget
  ├─ Chromers (lahuacadeltwee): flow.start bofa-transactions ─ signs in with the browser's saved password
  │                              run.get … until done        ─ downloads one CSV per account
  ├─ fetch each CSV the run delivered (GET /api/runs/<id>/files/<name>)
  ├─ budget service (imustai): POST /api/upload, one account at a time
  └─ budget sheet: TaskDeck's Update budget job, run here without the app (preview, or Write to sheet)
```

## Before building an automation: look first

```bash
cd src && python -m flow_maker list          # add --json for agents
```

Asks every host in [`flow-maker.toml`](flow-maker.toml) live and lists its flows (Chromers), jobs (Home
Runner) and services, plus Flow Maker's pipelines, each with what it delivers and how its last run went. A
flow recorded in Chromers shows up here by itself. A host that doesn't answer is listed with the reason.

## Run a pipeline

```bash
python -m flow_maker run bofa-to-budget                 # the browser runs the flow: a few minutes
python -m flow_maker run bofa-to-budget --dry-run       # the budget service only checks the files
python -m flow_maker run bofa-to-budget --only Daily    # one account
python -m flow_maker run bofa-to-budget --from-run bofa-transactions-20261217-092126   # reuse a flow run's files
python -m flow_maker run bofa-to-budget --sheet write   # and write the sheet (default: flow-maker.toml's `sheet`)
python -m flow_maker retry RUN_ID                       # a refused account, again, once its gap is filled
python -m flow_maker sheet                              # only the sheet step; --write to write it
python -m flow_maker runs                               # history (--json, --limit N); show RUN_ID for one, as JSON
```

**This acts on real bank accounts** (sign-in and downloads; nothing is paid or changed there). Ctrl+C
(or SIGTERM, which is how Home Runner cancels a run) stops the browser's flow too.

Each run is recorded in `~/flow-maker/runs/<pipeline>-<YYYYMMDD-HHMMSS>/` (`FLOW_MAKER_HOME` to move it):
`run.json` (rewritten after each step, so a killed run still shows how far it got) and the files it
handled. Bank exports: the folder is private to you.

It stops, saying why, when: the flow fails (with the address of its failure screenshot), a file's name
matches none of the accounts in `flow-maker.toml`, or an account has no file at all (the others are
still stored; the sheet step is skipped, since it would be worked out without that account).

**A lost connection** to the Chromers machine doesn't stop a run: the browser carries on without Flow Maker,
which tries again for up to 10 minutes, both while watching the browser and while fetching its files. Starting
a flow is never repeated, since it may have started even though no answer came back.

**A refused account** (the budget service's balance check: usually days missing between two downloads)
doesn't hold back the others: they're stored. But the run ends **needs attention**, the sheet step is
skipped, and the pipeline isn't clean until that account is stored: fill the gap (e.g. upload the
earlier period), then `retry RUN_ID`, which sends the kept file again and carries on to the sheet. A
later run that stores the account resolves it too (the balance check accepting it means nothing is
missing). Until then every run of the pipeline ends needs attention, and `list` shows the open ones.
Flow Maker never forces a file in.

**The pending rows** (`pending_flow = "bofa-processing"` in `flow-maker.toml`): after storing the exports,
a second Chromers flow reads each account's "Processing" rows off its activity page, which the bank's
downloads leave out. They go to the budget service's `POST /api/pending` (budget/README.md, "Feed for the
TaskDeck budget jobs") before the sheet step: amounts and balances in cents, each account read replacing
what the service had, `rows: []` when nothing is pending. A 5xx or a dropped connection is retried (the
call replaces, so a repeat is safe); a 400 is final. `balance` is the page's available balance ("Available
balance (as of today)", which counts the pending charges: what Update budget's check compares with the last
export plus the pending rows), from the account's balance file. The flow saves two files per account, told
apart by name (`-processing.csv` and `-balance.csv`, maybe with `-2`), taken only from the run's own file list.
Without a balance file, or one that can't be read for certain, it's sent as null (the service then uses the
first row's) and the alert says so. An account without a rows file isn't sent at all. If any of this fails, the run carries on with the
sheet; the log's "pending rows" step and the phone's alert say "Pending rows not updated" and why. An
account that wasn't read is left as the service had it. Skipped in a dry run and with `--from-run`.

**The sheet step** is TaskDeck's own Update budget (and Write to sheet), so the sheet comes out exactly
as the phone's button makes it. `sheet = "preview"` in `flow-maker.toml` works it out and writes nothing
(`budget-preview.txt` in the run's folder); `"write"` also writes the tabs.

TaskDeck's code is loaded from the **main checkout**, `~/develai/ScratchPatch/taskdeck/src`, not from
the worktree Flow Maker runs in (Home Runner's `~/develai/ScratchPatch-HomeRunner`): that copy only
changes when its branch merges main, so a budget fix on main would miss the next run. Another folder:
`FLOW_MAKER_TASKDECK_SRC=/path/to/taskdeck/src`, or `taskdeck_src` under `[sheet]`. A folder without
TaskDeck stops the step rather than falling back to another copy. The run's log (step "TaskDeck code")
and the end of `budget-preview.txt` say which folder and commit it used. The main checkout must be kept
on the latest main for this to help: `git -C ~/develai/ScratchPatch pull --ff-only`.

**On the phone:** the Wednesday run (Home Runner's `bank-to-budget-weekly` timer) reports how it ended
on CrossMess's flows channel: on failure, the stage it stopped at (signing in, downloading an account,
storing, writing the budget sheet) and the error, from the `Summary:` lines `run` prints.

## Setup on a machine

| What | Where |
|---|---|
| Chromers token (its own client, `scripts/token.sh new flow-maker` on lahuacadeltwee) | `~/.config/flow-maker/chromers-token`, mode 600 |
| Home Runner key (when it's installed) | `~/.config/home-runner/key` |
| Google service account key (the one TaskDeck uses), for the sheet step | `~/.config/flow-maker/google-service-account.json`, mode 600 |
| `rsa`, for that key: TaskDeck's Google sign-in needs it, and Flow Maker runs TaskDeck's code from source, so its own requirements never get installed | `sudo apt install python3-rsa` (system Python), or `pip install rsa` in a venv |

Chromers token: done on Velociraptor and imustai (2026-12-17). Google key and `rsa` (in
`~/flow-maker/.venv`): done on imustai. To revoke the Chromers token: `scripts/token.sh revoke flow-maker` on
lahuacadeltwee.

## Tests

```bash
PYTHONPATH=src python -m unittest discover -s tests
```

Against fake Chromers and budget services: the whole pipeline, a dry run, a failed flow, a refused
batch, an unknown file name, a bad token, and the catalog.

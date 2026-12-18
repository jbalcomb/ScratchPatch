# Flow Maker

Strings jobs on different machines into one **pipeline** that runs without you, keeps the files each step
handed over, and answers "what automation is there already?" for people and agents alike.
Python 3.11+. Plan and next steps: [PLAN.md](PLAN.md).

```
flow_maker run bofa-to-budget
  ├─ Chromers (lahuacadeltwee): flow.start bofa-transactions ─ signs in with the browser's saved password
  │                              run.get … until done        ─ downloads one CSV per account
  ├─ fetch each CSV the run delivered (GET /api/runs/<id>/files/<name>)
  └─ budget service (imustai): POST /api/upload, one batch: stored all together, or none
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
python -m flow_maker runs                               # history; show RUN_ID for one, as JSON
```

**This acts on real bank accounts** (sign-in and downloads; nothing is paid or changed there). Ctrl+C
stops the browser's flow too.

Each run is recorded in `~/flow-maker/runs/<pipeline>-<YYYYMMDD-HHMMSS>/` (`FLOW_MAKER_HOME` to move it):
`run.json` (rewritten after each step, so a killed run still shows how far it got) and the files it
handled. Bank exports: the folder is private to you.

It stops, saying why, when: the flow fails (with the address of its failure screenshot), a file's name
matches none of the accounts in `flow-maker.toml`, two files are for one account, or the budget service
refuses one (balance check). The budget service then stores nothing; Flow Maker never forces a file in.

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

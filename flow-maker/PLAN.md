# Flow Maker: Plan (draft)

Flow Maker strings jobs on different machines into one **pipeline** that runs without you, keeps what each
step delivered, and can be found by any agent without asking. First pipeline: **BofA exports → budget
service → budget sheet**.

## Words

* **Flow**: a browser task Chromers Odyssey replays (recorded by hand once). Lives on the Chromers machine.
* **Job**: a fixed command a machine will run on request (Home Runner's `jobs.toml`).
* **Pipeline**: Flow Maker's own: steps, each a flow, a job, or an HTTP call, with the files passed along.
* **Run**: one execution of any of these, with an id, a status, a log and its **deliverables** (files).

## Decided (2026-12-17)

* **Sign-in:** saved user ID and password in the Chromers browser profile. The recorded flow presses Sign
  in and the browser fills them. Nothing types a password. *Later:* a pairing-based approval like Google's
  ("Is this you?" pushed to the phone), backed by our own credentials service.
* **The BofA flow exists** and works on `lahuacadeltwee`: signs in, downloads all three accounts.
* **Machines:** `imustai` (AI Workstation) hosts services, Flow Maker included. Chromers stays on
  `lahuacadeltwee` (needs its own GUI session).
* **Deliverables:** Chromers serves the files any flow run produced, by run id. *Later:* shared storage
  (below).
* **Name:** `flow-maker` (branch `flow-maker`, worktree `C:\develai\ScratchPatch-FlowMaker`).

## Discoverable: never having to ask "is there a flow for that?"

Each machine already knows its own list; what's missing is one place to ask and a reason for an agent to ask it.

1. **Each host lists itself, with what it needs and what it delivers.** Chromers: `flow.list` (add
   `delivers`, e.g. "3 CSVs: checking, bills, savings", and the last run's status). Home Runner: `GET /jobs`.
2. **Flow Maker keeps the list of hosts** (`hosts.toml`: name, address, kind, token file) and its own
   pipelines, and answers one question across all of them:
   `python -m flow_maker list` → every flow, job and pipeline, where it runs, what it delivers, when it last
   ran and whether that worked.
3. **Agents find it without being told:** an MCP server (`flow_maker mcp`: `list`, `describe`, `run`,
   `run_status`, `deliverables`) added to Claude Code on the machines you work from, and a short pointer in
   ScratchPatch's root README/CLAUDE.md: "Before building an automation, run `flow_maker list`."
4. **New flows show up by themselves**: record one in Chromers and it's in the list. No registry to edit.

## Deliverables

**Now:** a change in Chromers (its own repo):
* `flow.start` returns a run id right away (a 20-minute HTTP call is fragile); `flow.run` stays for the CLI.
* `GET /api/runs?flow=…`, `GET /api/runs/<id>` (the existing `run.json`), `GET /api/runs/<id>/files/<name>`,
  only files inside that run's record. Same token as everything else.

Flow Maker fetches them and keeps a copy per pipeline run on `imustai` (`~/flow-maker/runs/<id>/`).

**Later: shared storage.** Yes, S3 is the thing people mean: an *object store*, files ("objects") in
"buckets", read and written over HTTP with a key. You don't need Amazon for it. **MinIO** or **Garage** run
in one Docker container on `imustai` and speak the same API, so Chromers, Flow Maker, photo-ocr and
pdf-parser could all drop deliverables into one place, reached as a Tailscale Service (`files.…ts.net`).
A plain network share (Samba) is simpler but awkward from the phone and from code on Linux.

## Where Home Runner fits

Home Runner is a tiny always-on web service with a **fixed menu**: the phone says "run job X with these
values", it runs that one command on its machine, one at a time, and keeps the log. It knows nothing about
what the jobs do. It isn't running anywhere reachable now.

Flow Maker needs exactly that underneath it (a queue, run history, an API the phone already has a client
for), so: **install Home Runner on `imustai` and run pipelines as Home Runner jobs**
(`python -m flow_maker run bofa-to-budget`). Flow Maker is the pipeline logic, the catalog and the MCP
server; Home Runner is what starts and records them. Its planned schedules give the weekly run. If Home
Runner later needs to grow (pipelines as first-class runs, steps visible on the phone), it's ours to change.

## Pipeline: `bofa-to-budget`

1. `flow.start bofa-…` on Chromers; wait for the run to finish.
2. Fetch its three CSVs.
3. `POST https://budget.tailc54221.ts.net/upload?account=…&name=…` for each. A 409 (balance check) stops the
   pipeline and says why; nothing is forced.
4. TaskDeck budget job, headless (`python -m taskdeck run budget --commit`): reads the sheet and the feed,
   writes TimeLine, Projected, ThisWeek and Reconcile. Needs the Google service-account key on `imustai`.
5. Report through Courier: rows added per account, balances ahead, warnings, or the failing step with its
   screenshot.

## Order of work

1. ~~Chromers: run ids, `flow.start`, deliverables endpoints, `delivers` in `flow.list` (chromers repo).~~
   Done 2026-12-17, branch `flow-maker` in chromers-odyssey, running on lahuacadeltwee.
2. ~~Flow Maker: hosts file, `list`, and `run bofa-to-budget` steps 1–3.~~ Done 2026-12-17; ran for real from
   Velociraptor that evening (all three accounts stored, uploads #17-19, after a savings refusal and three
   failed browser runs).
3. TaskDeck headless runner; step 4.
4. Courier report; step 5.
5. Home Runner on `imustai` with the pipeline as a job; a Bank → Budget tile on the phone (home-runner branch,
   2026-12-23). Then the weekly schedule.
6. MCP server and the README/CLAUDE.md pointer.
7. Later: object store; credentials service with phone approval.

## Needs from you

* ~~A Chromers token for Flow Maker~~: done, in `~/.config/flow-maker/chromers-token` on imustai and Velociraptor.
* The Google service-account key on `imustai` (the same `.json` TaskDeck uses), for step 3.

## Notes

* Sign-in is a separate flow (`bofa-login`, added on lahuacadeltwee by its own session) that
  `bofa-transactions` runs when it finds you signed out.
* The flow's account names map to the budget's accounts in `flow-maker.toml`; `SV2` carries none of the
  budget's file-name words, so the mapping is explicit rather than guessed.

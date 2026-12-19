# PRD: The journal

**Status:** Draft v2, 2026-12-19
**Owner:** James
**Audience:** the agents building any ScratchPatch project. Every project that does work writes to the journal.
The decision behind it is in [taskdeck/docs/DECISIONS.md](../taskdeck/docs/DECISIONS.md), "Every run is
recorded in full, with its files, in one journal for every project".

---

## 1. Summary

Every piece of work any ScratchPatch program does is recorded in full: what went in (including its files),
every model call with its prompt and answer, each step, what came out and what was written where. It's one
journal for every project: TaskDeck on the phone and the desktop, and the services on the AI Workstation
(voice-rec, photo-ocr, pdf-parser, budget, recommender, CrossMess, home-runner, discord-capture, taskdeck-keys),
and Tab Ledger in Chrome.

A record is written where the work happens first, so nothing is lost without a connection. It's then sent to
the journal service on the AI Workstation, which keeps it and its files permanently. When one program calls
another (TaskDeck sends a photo to photo-ocr, which asks llama.cpp), their records are linked, so one request
can be followed end to end. The service also copies recent records and their files to Google Drive, where an
agent in a cloud session (which can't reach the tailnet) can read them.

## 2. Why

The projects are experimental, and James needs to be able to look back at what actually happened. Today he
can't:

- **Inputs are lost.** A Daily Log's text is kept only in the phone's run history: the newest 100 runs
  across all TaskDeck jobs, a list for the screen, not a record. The parser never read the hours in the
  "6 batches for 8 hours and 24 minutes" line, so three months of Active Hours went missing, and only the logs
  still in that list can be read again.
- **Why something happened is lost.** When a model falls back (the AI Workstation skipped, Gemini answered),
  the reason was thrown away until a trace was added on 2026-12-18. Those traces stay on the phone (the newest
  20) and reach Drive only when the Google account happens to be unlocked.
- **Each program does its own thing.** TaskDeck's background tasks have traces, its foreground jobs had none;
  each service logs to its own container output, if anything; nothing keeps the files a run was about.
- **A request can't be followed.** When a voice note is transcribed badly, nothing ties the phone's upload,
  voice-rec's transcription and the model's answer together.

## 3. Goals and non-goals

**Goals**
- One record per run, for every program, written the same way by all of them. Nothing opts out.
- Complete enough to replay a run: the exact inputs and files, and every model call's request and answer.
- Records across programs linked, so one request is followed end to end.
- Nothing lost to a missing connection, a dropped request, a killed app, a restarted container, or a lost phone
  (once sent).
- Kept permanently on the workstation, files included.
- Readable by an agent without access to the tailnet: a copy of recent records and their files in Google Drive.
- Lets a program fill in a field it learns to read later from past inputs (Daily Log's Active Hours is first).

**Non-goals (for now)**
- Dashboards or metrics. Field names follow OpenTelemetry's where one exists, and the links between programs
  use its `traceparent` header, so a dashboard can read the journal later.
- Sampling, or dropping old records or files. Everything is kept.

## 4. What is recorded

### 4.1 A run

A run is one unit of work, whatever the program:

| Program | A run |
|---|---|
| TaskDeck (phone, desktop) | one Parse or Save of a job, or one background task (e.g. Extract Archive) |
| A workstation service | one request it handles (voice-rec transcribes a note, photo-ocr reads a receipt), or one scheduled job (recommender's Spotify capture, discord-capture's sync) |
| Tab Ledger | one capture or summary |

| Field | What |
|---|---|
| `id` | UUIDv7, made where the run starts. Time-ordered; the key that makes retries safe. |
| `trace`, `parent` | the end-to-end request this run is part of, and the run that started it (§5) |
| `source` | the program and where it runs: `taskdeck` on James's phone, `photo-ocr` on imustai… |
| `version` | the program's version (git commit or app version), platform, runtime |
| `job`, `kind` | what ran: the job or endpoint, and `parse`, `save`, `task`, `request` or `scheduled` |
| `started`, `ended` | the source's clock (UTC); the service adds `received` (its own clock) |
| `status` | `done`, `failed`, `cancelled`, or `running` (a run that was killed) |
| `inputs` | every input as given, except fields marked private (§9) |
| `settings` | the settings that aren't secret (e.g. a job's model order, a sheet's tab) |
| `result` | what came out: a preview, a transcript, the rows saved and where, the files written |
| `error` | the message shown, and the traceback |
| `assets` | every file the run read or wrote (§6), by hash |

### 4.2 Events inside a run

In order, each with its time:

| Event | What |
|---|---|
| `step` | a step: name, ok, seconds, error |
| `model` | one model call: which endpoint (label, host, model name), the full prompt (system and user, with any image or audio as an asset), the raw answer, HTTP status, seconds, tokens if given, the error. Also a model skipped as not reachable, and why. |
| `http` | every other request: method, host, path (no query string), status, bytes, seconds, error, and the run it reached if that program journals too |
| `note` | waits and pauses: waiting for Wi-Fi, no connection, paused, resumed |
| `app`, `network` | TaskDeck: app to background and back; Wi-Fi and mobile changes |
| `asset` | a file read or written: its role (input, output, model input), name, type, size, hash |
| `heartbeat` | a long run's progress every 30 s, so a stall shows |

TaskDeck's existing trace events (`taskdeck.core.trace`) become journal events; its trace files are retired
once the journal is in place (§14).

## 5. Following a request across programs

- Every request one ScratchPatch program makes to another carries a W3C `traceparent` header with the trace
  ID and the calling run's ID. The program receiving it records its own run with that `trace` and `parent`.
- A request to a program that doesn't journal (Google's APIs, Gemini) is an `http` or `model` event on the
  caller's run.
- `GET /api/traces/<trace>` returns every run of a request, in order, across programs.

## 6. Files (assets)

A record without the files it was about can't be replayed, so the files are part of the record.

- **Every file a run reads or writes is stored:** photos, audio, PDFs, archives, exports, images sent to a
  model, files written to Drive. Each is stored once, by its SHA-256 hash: the same photo in ten runs is kept
  once.
- **On the device:** a file the run might lose (a temporary file, a photo the user may delete, an upload in
  progress) is copied into the local journal's file area when the run uses it. A file that stays where it is
  (in Downloads, in the gallery) is read from there when it's sent, and its hash is checked; if it changed or
  is gone by then, the record says so.
- **Sending:** `HEAD /api/assets/<hash>` first, so a file the service has is never sent again. Then
  `PUT /api/assets/<hash>` in 8 MB pieces with `Content-Range`, resumed from the last piece the service
  confirms after a dropped connection. The service checks the hash before keeping it.
- **Phone data:** records go over any connection. Files over 10 MB wait for Wi-Fi when the job that used them
  is set to Wi-Fi only.
- **On the workstation:** `~/journal/assets/<first 2 hash characters>/<hash>`. The service reports its disk
  use in `GET /api/health`, and a notification goes to `imustai-alerts` when the disk is 80% full.

## 7. On the device: the local journal

For TaskDeck and Tab Ledger, and for any service when the journal service is down:

- An SQLite file (TaskDeck: `journal.db` next to `state.json`), in WAL mode, with one writer thread, so the
  program's own threads never wait on the disk. Copied files sit next to it.
- A run's record is written when it starts and updated as events arrive, so a killed program leaves a
  `running` record with everything up to that moment.
- Each record and file is marked as sent once the service has confirmed it.
- **Kept on the device:** everything unsent, always. Sent records for 30 days, and sent copied files for 7
  days, up to 500 MB together, whichever is less.
- If the disk is full, the work still runs; the journal says so as soon as it can write again (TaskDeck: in
  Settings).

The workstation services use the same client library (Python, in `journal/client/`), so they get the same
local outbox: a journal service that's down or restarting loses nothing.

## 8. Sending

### 8.1 When

- After every run ends.
- TaskDeck: when the app starts or comes back from the background, and when the network connects.
- Every 15 minutes while records are waiting (TaskDeck: while the app is open).

### 8.2 How

- `POST /api/records` with a batch of up to 100 records or 1 MB, whichever comes first; a record is sent
  after the files it names.
- The service stores each record by its `id` and ignores one it already has, so a retry after a dropped
  connection, a lost answer, a timeout or a 5xx never duplicates anything. It answers with the IDs it now
  holds; only those are marked as sent.
- A record still `running` is sent, and replaced when it ends (same `id`, newer revision).
- Failures back off: 30 s, 1 min, 2 min… up to 30 min.
- Timeouts: 10 s to connect, 60 s for a batch, 120 s for one 8 MB piece of a file.

### 8.3 What the user sees

Nothing while it works. TaskDeck's Settings → Diagnostics shows the service's address, "Last sent 12:04", and
"N records (X MB of files) waiting since …" when it hasn't reached the service in over a day. No warnings on job
screens.

## 9. What is never recorded

- Fields marked private, files marked private, and every credential (`secret=True` settings, the vault,
  tokens, service-account keys, `.env` files).
- Authorization headers, and query strings (some APIs put keys there).
- Before a record is stored it passes a redaction check that removes anything shaped like a known key (Google
  `AIza…` and `AQ.…`, bearer tokens, private-key blocks). A test runs it on every program's records.

## 10. The journal service

Its own project, `journal/`, with the same pattern as `taskdeck-keys`:

- Python, standard library HTTP server, SQLite (WAL) for records, files on disk by hash, in Docker Compose.
- Local port **8104**, reached as `https://imustai.tailc54221.ts.net:8450` through Tailscale Serve. These are
  the next free ports in the README's table today; they get recorded there and in the platform registry doc
  when the service is built. Services on the workstation reach it on localhost.
- Data in `~/journal` (folder 0700, files 0600). A nightly SQLite backup copy, the newest 14 kept; files are
  never changed once written, so they need no copies of their own beyond the workstation's backups.
- Each source has a token: TaskDeck pairs the way the keys service does (`python -m journal pair`); a
  workstation service gets one in its own `.env` (`JOURNAL_TOKEN`). TaskDeck stores its token as a credential,
  so it syncs with the other keys once the keys service is in use.

**API**

| | |
|---|---|
| `GET /api/health` | up, version, record count, disk use |
| `POST /api/records` | a batch of records (§8.2) |
| `HEAD`, `PUT`, `GET /api/assets/<hash>` | is it there; send it in pieces (§6); fetch it |
| `GET /api/records?source=&job=&kind=&since=&until=&status=` | records matching, newest first, paged |
| `GET /api/records/<id>` | one record with its events and its files' hashes |
| `GET /api/traces/<trace>` | every run of one request, across programs (§5) |

**Command line** on the workstation: `find` (by source, job, date, status, model outcome), `show <id>`,
`trace <id>`, `asset <hash>` (copy a file out), `export` (JSON lines for a date range), `pair`, `sources`,
`revoke`.

## 11. The Drive copy, for agents

Agents in cloud sessions can't reach the tailnet, but they can read Google Drive.

- The service writes to **My Drive → ScratchPatch journal**: one file per day, `YYYY-MM-DD.jsonl` (every
  record of that day, events included), refreshed every 10 minutes while the day has new records.
- Next to it, `YYYY-MM-DD.summary.txt`: one line per run (time, source, job, status, which model answered and
  why any were skipped, the error), for reading at a glance.
- The day's files go in `assets/YYYY-MM-DD/`, named by hash with their extension, up to 25 MB each. A bigger
  file is listed with its hash, and `journal asset <hash> --to-drive` copies it when it's needed.
- Days older than 60 days are removed from Drive; the workstation keeps them.
- The service uses a Google service account kept on the workstation (not in the repo), with the Drive folder
  shared to it. James shares the folder once during setup.
- If Drive can't be reached, it tries again on the next refresh; nothing waits for it.

## 12. Using it

- **Debugging:** "Why was the workstation skipped on 12/13?" is one `find` on the workstation, or one Drive
  file for an agent. "Why did this voice note come out garbled?" is one `trace`: the phone's upload, the audio
  itself, voice-rec's transcription run and the model's answer.
- **Filling fields in later:** a program can ask the service for its past runs' inputs and re-read them. First
  use: Daily Log reads Active Hours from the "batches for … hours" line, and Reconcile fills in the rows where
  it's empty from the journaled logs (shown before applying, as all Reconcile fixes are).
- **Importing what's left:** on its first run, the new TaskDeck copies the phone's run history (its stored
  inputs) and trace files into the journal, marked `imported`, so what's still on the phone isn't lost.

## 13. Failure cases the build must be tested against

Each is run, not just reasoned about:

- No connection at all for days, then a backlog of thousands of records and gigabytes of files.
- The connection drops mid-batch and mid-file; the service answered but the answer was lost; a 5xx; a timeout.
- The same batch and the same file sent twice; several sources sending at once.
- The program killed during a run, and during a send; the journal container restarted during a write.
- A file changed or deleted on the phone before it was sent.
- The workstation's disk full.
- A source's clock wrong by hours.
- Drive unreachable, or the service account's access removed.
- Every program's records checked for secrets (§9).

## 14. Build order

1. The journal service, its client library (with the local outbox) and their tests, and setup steps in the
   README.
2. TaskDeck on the phone: the local journal, written by every job (all runs go through one place: `JobScreen`
   for Parse and Save, `TaskManager` for tasks), with files, and sending (§8) with the Settings status.
3. The Drive copy (§11).
4. The import of what's on the phone (§12).
5. Daily Log reads Active Hours, and Reconcile fills it in from the journal.
6. The workstation services, one at a time, starting with those TaskDeck calls (voice-rec, photo-ocr,
   pdf-parser), then the scheduled ones (recommender, discord-capture), with `traceparent` linking them.
7. TaskDeck Desktop (C++) and Tab Ledger (JavaScript), with their own small clients for the same API.
8. Retire TaskDeck's trace files and their Drive copy once the journal has run alongside them for two weeks.

## 15. Open questions

- How much disk space on imustai the journal may use before old files move elsewhere (a second disk, cold
  storage). Nothing is deleted either way.

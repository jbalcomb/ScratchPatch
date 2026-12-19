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
can be followed end to end. The service also copies every record and file to Google Drive, which is both the
off-site copy and where an agent in a cloud session (which can't reach the tailnet) reads them. Older files
move to an external drive; nothing expires (§15).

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
- Kept permanently, files included, with an off-site copy, and within limits that protect the workstation
  without losing what matters (§15).
- Readable by an agent without access to the tailnet: everything is copied to Google Drive.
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

- **Every file a run reads or writes is kept:** photos, audio, PDFs, archives, exports, images sent to a
  model, files written to Drive. Each is stored once, by its SHA-256 hash: the same photo in ten runs is kept
  once.
- **A file already kept permanently elsewhere isn't copied again:** a photo in Immich, a file in Google Drive,
  voice-rec's own copy of a recording. The record names where it is (Immich asset ID, Drive file ID, path)
  with its hash, and the journal checks the hash when it records it and again when it archives (§15). Only
  files that exist nowhere else are copied: temporary files, downloads, crops and images sent to a model,
  transcoded audio, anything the user may delete.
- **On the device:** a file the run might lose (a temporary file, a photo the user may delete, an upload in
  progress) is copied into the local journal's file area when the run uses it. A file that stays where it is
  (in Downloads, in the gallery) is read from there when it's sent, and its hash is checked; if it changed or
  is gone by then, the record says so.
- **Sending:** `HEAD /api/assets/<hash>` first, so a file the service has is never sent again. Then
  `PUT /api/assets/<hash>` in 8 MB pieces with `Content-Range`, resumed from the last piece the service
  confirms after a dropped connection. The service checks the hash before keeping it.
- **Phone data:** records go over any connection. Files over 10 MB wait for Wi-Fi when the job that used them
  is set to Wi-Fi only.
- **On the workstation:** `~/journal/assets/<first 2 hash characters>/<hash>`. How much it may use, and where
  older files go, is in §15.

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
- Data in `~/journal` (folder 0700, files 0600). Backups are in §15.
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
- The day's files go in `assets/YYYY-MM-DD/`, named by hash with their extension, whatever their size (large
  ones in resumable pieces). Nothing is removed from Drive: it's also the journal's off-site copy (§15).
- Nothing is kept out of the Drive copy: James's Drive already holds more sensitive material than these
  records, so excluding sources isn't worth the complexity.
- The service uses a Google service account kept on the workstation (not in the repo), with the Drive folder
  shared to it. James shares the folder once during setup.
- If Drive can't be reached, it tries again on the next refresh; nothing waits for it. Drive accepts at most
  750 GB of uploads a day per account; a backlog bigger than that spreads over several days.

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
- Drive unreachable, the service account's access removed, or Drive's daily upload limit (750 GB) reached.
- Velociraptor sleeping or shut down in the middle of a pass; the 8 TB drive missing or full; a file whose
  copy on the drive doesn't match its hash; the 2 TB drive unplugged when the nightly backup runs.
- The workstation's disk reaching the soft limit, then the reserve, with failed runs' files still kept.
- A source looping (the same job every minute) and one sending ten times its usual volume.
- Every program's records checked for secrets (§9).

## 14. Build order

1. The journal service, its client library (with the local outbox) and their tests, and setup steps in the
   README.
2. TaskDeck on the phone: the local journal, written by every job (all runs go through one place: `JobScreen`
   for Parse and Save, `TaskManager` for tasks), with files, and sending (§8) with the Settings status.
3. The Drive copy (§11), the space limits and runaway throttling (§15.3–15.4), and the archive and backup
   passes (§15.2): the archive agent on Velociraptor, the nightly backups to the 2 TB drive and Drive.
4. The import of what's on the phone (§12).
5. Daily Log reads Active Hours, and Reconcile fills it in from the journal.
6. The workstation services, one at a time, starting with those TaskDeck calls (voice-rec, photo-ocr,
   pdf-parser), then the scheduled ones (recommender, discord-capture), with `traceparent` linking them.
7. TaskDeck Desktop (C++) and Tab Ledger (JavaScript), with their own small clients for the same API.
8. Retire TaskDeck's trace files and their Drive copy once the journal has run alongside them for two weeks.

## 15. Space, retention and archiving

Nothing expires. Records and files are moved, never deleted, except on purpose (`journal purge`, below).

### 15.1 Where things are kept

| Tier | What | Kept |
|---|---|---|
| **Hot:** the workstation (`~/journal`) | every record; files from the last 90 days | records forever; files until archived |
| **Off-site:** Google Drive (My Drive → ScratchPatch journal) | every record and every copied file (§11) | forever |
| **Archive:** the 8 TB drive on Velociraptor (3 TB free today) | every copied file older than 90 days, by hash | forever |
| **Backups:** the 2 TB drive, plugged into imustai for good | the records database, the service's settings | the newest 30 nightly copies, then one a month |

- Drive has about 5 TB with about 5 GB used, so it holds everything off-site at no cost. No paid cold
  storage.
- A file leaves the workstation only when the archive drive and Drive both have it and both copies match its
  hash. So every file always has at least two copies, one of them off-site.
- The records themselves are small (a few GB a year), so all of them stay hot, and searching always finds
  everything. `journal asset <hash>` fetches an archived file from Velociraptor if it's on, or from Drive.
- The records database's nightly backup also goes to Drive (it's small), so a fire or theft at home loses
  nothing either.
- The 1 TB drive is spare: a second copy of the archive if the 8 TB drive fills or starts to fail.

### 15.2 Archiving to Velociraptor

The 8 TB drive stays attached to Velociraptor (Windows 10, on the tailnet), which isn't always on.

- **An archive agent on Velociraptor pulls from the journal,** rather than the workstation pushing to it. It
  runs as a scheduled task (at logon and every hour, like CrossMess's device agent there), so whenever
  Velociraptor is on, it catches up.
- Each pass asks the service which files are due (`GET /api/archive/due`), fetches each one in 8 MB pieces
  (resumed after a drop, or after Velociraptor sleeps), writes it to the drive under its hash, reads it back
  to check the hash, then confirms it (`POST /api/archive/confirm`). Only confirmed files count as archived.
- The drive is found by its volume ID, not its letter, so a changed drive letter doesn't matter. If it isn't
  there, the agent does nothing and says so in its check-in.
- The agent checks in with the service on every pass (free space on the drive, files done, errors), and the
  service reports it in `GET /api/health`.
- If archiving falls more than 14 days behind (Velociraptor off, the drive missing), or hot use is over its
  soft limit, the notice says Velociraptor's archive pass is behind and why.
- When the drive is over 90% full, a notice says so before its pass fails, and it's time for the 1 TB spare
  or a bigger drive.
- Its token can only fetch files due for archiving and confirm them: it can't read records.

The 2 TB drive's backups run on imustai itself, nightly, and need nothing from Velociraptor.

### 15.3 How much the workstation may use

The rule throughout: **the journal never stops the actual work, never drops a record, and a file from a run
that went wrong is the last thing to give way.** Missing a file when something fails costs more than disk.

- **Soft limit: 10% of the workstation's disk** (180 GB of imustai's 1.8 TB). Nothing is refused. Crossing
  it makes more files due for archiving (the oldest first, even under 90 days) and sends one notice to
  `imustai-alerts` that the journal is growing faster than planned.
- **Hard limit: the disk's reserve, not a percentage.** Files keep being copied as long as the disk keeps
  the larger of 15% or 50 GB free (270 GB on imustai) for everything else on the workstation: a full disk
  breaks every service, the journal included. Only when copying a file would break that reserve does the
  journal stop copying ordinary files. With 1.2 TB free today, that's about 900 GB of room, shared with
  whatever else grows on the disk.
- **Emergency allowance: 5 GB inside the reserve,** used only for files from failed runs, model fallbacks
  and errors, so those are still kept when nothing else is.
- **What gives way under pressure, in order:**
  1. Hot copies of files already safe on the archive drive and in Drive (always allowed to go).
  2. Archiving the oldest hot files early.
  3. Sampling a source that's running away (§15.4).
  4. Not copying files from routine successful runs: the record is kept, with the file's hash and where it
     was, marked "file not kept: store full".

  Files from failed runs and errors come last, and records are never dropped.

### 15.4 A source that's running away

Limits apply to the source at fault, not to everyone. A source counts as running away when it's far outside
its own normal behaviour:

- its bytes per hour are more than 10 times its own busiest normal hour (its 30-day 95th percentile), and
  over 1 GB an hour, so a quiet source's first big day isn't flagged;
- or the same job runs over and over, minutes apart, with the same result or the same error (a loop);
- or it writes files much bigger than it ever has before.

Then:
- **Only that source is throttled.** Its records are always kept.
- **Its files:** the first ones of the burst are kept in full, then a sample (one in ten), plus every file
  from a failed run.
- **An alert** goes to `imustai-alerts` naming the source, the job and what triggered the throttle.
- **The throttle lifts** when the source's rate has been back to normal for an hour, or when James lifts it
  with `journal unthrottle <source>`.

### 15.5 On the phone

The same rules, against the phone's free space: 500 MB of journal is the soft limit, and the hard limit
keeps 1 GB free for the phone. Unsent records are always kept. A file that can't be copied is recorded with
its hash and where it was, and Settings says so.

### 15.6 Removing something on purpose

`journal purge <record or hash>` removes a record or file everywhere it's kept: the workstation, Drive, the
archive drive (on its next pass), and the backups as they rotate. It's for a secret that slipped past
redaction, or anything James wants gone. Each purge is itself recorded (what, when, why), without the
content.

### 15.7 Watching the journal itself

- A Gatus check on `GET /api/health`, which reports disk use against both limits, the oldest unsent record
  per source, when each drive's pass last ran, and when the Drive copy last succeeded.
- Alerts to `imustai-alerts` for: a source's backlog not draining for a day, the soft limit, the reserve
  reached, a runaway throttle, an archive pass more than 14 days behind, the Drive copy failing for a day.

### 15.8 Changes to the record format

Every record carries a format version. Readers accept every older version, so the format can change without
breaking stored records.

## 16. Open questions

None right now.

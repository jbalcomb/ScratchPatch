# PRD: The TaskDeck journal

**Status:** Draft v1, 2026-12-19
**Owner:** James
**Audience:** the agents building TaskDeck and its services. The decision behind it is in
[DECISIONS.md](DECISIONS.md), "Every job run is recorded in full, on the device first and then on the
workstation".

---

## 1. Summary

Every run of every TaskDeck job is recorded in full: what went in, every model call with its prompt and
answer, each step, what came out and what was written where. The record is written on the device first, so
nothing is lost without a connection. It's then sent to a journal service on the AI Workstation, which keeps
it permanently. The service also copies recent records to Google Drive, where an agent in a cloud session
(which can't reach the tailnet) can read them.

## 2. Why

TaskDeck is experimental, and James needs to be able to look back at what actually happened. Today he can't:

- **Inputs are lost.** A Daily Log's text is kept only in the phone's run history: the newest 100 runs
  across all jobs, a list for the screen, not a record. The sheet holds only the values pulled out of it.
  The parser never read the hours in the "6 batches for 8 hours and 24 minutes" line, so three months of
  Active Hours went missing, and only the logs still in that list can be read again.
- **Why something happened is lost.** When a model falls back (the AI Workstation skipped, Gemini answered),
  the reason was thrown away until a trace was added on 2026-12-18. Those traces are on the phone (newest 20)
  and copied to Drive only when the Google account happens to be unlocked.
- **Each job did its own thing.** Background tasks had traces; foreground jobs had nothing; no job kept its
  inputs or the model's answers.

## 3. Goals and non-goals

**Goals**
- One record per job run, for every job, written the same way by all of them; no job opts out.
- Complete enough to replay a run: the exact inputs, and every model call's request and answer.
- Nothing lost to a missing connection, a dropped request, a killed app or a lost phone (once synced).
- Kept permanently on the workstation.
- Readable by an agent without access to the tailnet: a copy of recent records in Google Drive.
- Lets a job fill in a field it learns to read later from past inputs (Daily Log's Active Hours is first).

**Non-goals (for now)**
- Dashboards or metrics. Field names follow OpenTelemetry's where one exists, so a dashboard can read the
  journal later.
- The other ScratchPatch services (voice-rec, photo-ocr, budget) writing to it. The API allows it later.
- Storing large files (photos, audio, archives) in the journal: see §6.4.
- Sampling, or dropping old records. Everything is kept.

## 4. What is recorded

### 4.1 A run

One record per job run. A run is one **Parse** or one **Save** of a foreground job, or one background task
(e.g. Extract Archive).

| Field | What |
|---|---|
| `id` | UUIDv7, made on the device when the run starts. Time-ordered; the key that makes retries safe. |
| `device` | the device's name and ID (the same ones the keys service uses) |
| `app` | app version, platform, Python version |
| `job`, `kind` | the job's ID, and `parse`, `save` or `task` |
| `started`, `ended` | the device's clock (UTC); the service adds `received` (its own clock) |
| `status` | `done`, `failed`, `cancelled`, or `running` (a run the app was killed during) |
| `inputs` | every input field as entered, except fields marked private (§7) |
| `settings` | the job's settings that aren't secret (e.g. the model order, the sheet's tab) |
| `result` | what the preview showed (Parse), or what was saved and where (Save: sheet rows, Drive files) |
| `error` | the message shown, and the traceback |
| `parent` | for a Save, the Parse it saves; for a follow-on job (Reconcile after a save), the run that started it |

### 4.2 Events inside a run

In order, each with its time:

| Event | What |
|---|---|
| `step` | a pipeline step: name, ok, seconds, error |
| `model` | one model call: which endpoint (label, host, model name), the full prompt (system and user), the raw answer, HTTP status, seconds, tokens if given, the error. Also a model skipped as not reachable, and why. |
| `http` | every other request: method, host, path (no query string), status, bytes, seconds, error |
| `note` | waits and pauses: waiting for Wi-Fi, no connection, paused, resumed |
| `app`, `network` | app to background and back; Wi-Fi and mobile changes |
| `file` | a file read or written: name, size, SHA-256 (not its content) |
| `heartbeat` | for background tasks: progress every 30 s, as the traces do now |

The existing trace events (`taskdeck.core.trace`) become journal events; the trace files are retired once the
journal is in place (§10).

## 5. On the device: the local journal

- An SQLite file next to `state.json` (`journal.db`), in WAL mode, with one writer thread, so job threads
  never wait on the disk.
- A run's record is written when it starts and updated as events arrive, so a killed app leaves a `running`
  record with everything up to that moment.
- Each record is marked as sent once the service has confirmed it.
- **Kept on the device:** unsent records always. Sent records for 30 days, or up to 200 MB, whichever is less,
  so recent history can be read on the phone without a connection.
- If the disk is full, the job still runs; the journal says so in Settings as soon as it can write again.

## 6. Sending to the workstation

### 6.1 When

- After every run ends.
- When the app starts or comes back from the background.
- Every 15 minutes while the app is open and records are waiting.
- When the network changes to a connected state.

### 6.2 How

- `POST /api/records` with a batch of up to 100 records or 1 MB, whichever comes first.
- The service stores each record by its `id` and ignores one it already has, so a retry after a dropped
  connection, a timeout or a 5xx never duplicates anything. It answers with the IDs it now holds; only those
  are marked as sent.
- A record still `running` is sent and replaced later when it ends (same `id`, newer revision).
- Failures back off: 30 s, 1 min, 2 min… up to 30 min. A partial answer marks only what it confirms.
- Timeouts: 10 s to connect, 60 s for a batch.

### 6.3 What the user sees

Nothing while it works. In Settings → Diagnostics: the service's address, "Last sent 12:04", and "N records
waiting since …" when it hasn't reached the service in over a day. No warnings on job screens.

### 6.4 Large files

Records name files by name, size and SHA-256 but don't carry them. Photos and audio already go to the
workstation services that use them; the journal links to those by ID. Revisit if a replay needs a file that
isn't kept anywhere.

## 7. What is never recorded

- Fields marked private on a job, and every credential (`secret=True` settings, the vault, tokens).
- Authorization headers, and query strings (some APIs put keys there).
- Before a record is stored on the device it passes a redaction check that removes anything shaped like a
  known key (Google `AIza…` and `AQ.…`, bearer tokens, private-key blocks). A test checks this on every job.

## 8. The journal service (`taskdeck-journal`)

Its own top-level folder, with the same pattern as `taskdeck-keys`:

- Python, standard library HTTP server, SQLite (WAL), in Docker Compose.
- Local port **8104**, reached as `https://imustai.tailc54221.ts.net:8450` through Tailscale Serve. These are
  the next free ports in the README's table today; they get recorded there and in the platform registry doc
  when the service is built.
- Data in `~/taskdeck-journal` (folder 0700, files 0600). A nightly SQLite backup copy, the newest 14 kept.
- Each device has a token, paired the way the keys service pairs (`python -m journal_service pair`). The
  token is stored on the device as a credential, so it syncs with the other keys once the keys service is in use.

**API**

| | |
|---|---|
| `GET /api/health` | up, version, record count |
| `POST /api/records` | a batch of records (§6.2) |
| `GET /api/records?job=&kind=&since=&until=&status=` | records matching, newest first, paged |
| `GET /api/records/<id>` | one record with its events |

**Command line** on the workstation: `find` (by job, date, status, model outcome), `show <id>`, `export`
(JSON lines for a date range), `pair`, `devices`, `revoke`.

## 9. The Drive copy, for agents

Agents in cloud sessions can't reach the tailnet, but they can read Google Drive.

- The service writes to **My Drive → TaskDeck journal**: one file per day, `YYYY-MM-DD.jsonl` (every record
  of that day, events included), refreshed every 10 minutes while the day has new records. Days older than
  60 days are removed from Drive (the workstation keeps them).
- Next to it, `YYYY-MM-DD.summary.txt`: one line per run (time, job, kind, status, which model answered and
  why any were skipped, the error) for reading at a glance.
- The service uses a Google service account kept on the workstation (not in the repo), with the Drive folder
  shared to it. James shares the folder once during setup.
- If Drive can't be reached, it tries again on the next refresh; nothing on the workstation waits for it.

## 10. Using it

- **Debugging:** "Why was the workstation skipped on 12/13?" is one `find` on the workstation, or one Drive
  file for an agent.
- **Filling fields in later:** a job can ask the service for its past runs' inputs and re-read them. First
  use: Daily Log reads Active Hours from the "batches for … hours" line, and Reconcile fills in the rows where
  it's empty from the journaled logs (shown before applying, as all Reconcile fixes are).
- **Importing what's left:** on its first run, the new version copies the phone's run history (its stored
  inputs) and its trace files into the journal, marked `imported`, so what's still on the phone isn't lost.

## 11. Failure cases the build must be tested against

Each is run, not just reasoned about:

- No connection at all for days, then a backlog of thousands of records.
- The connection drops mid-batch; the service answered but the answer was lost; a 5xx; a timeout.
- The same batch sent twice; two devices sending at once.
- The app killed during a run, and during a send.
- The service restarted during a write; the workstation's disk full.
- The device's clock wrong by hours.
- Drive unreachable, or the service account's access removed.
- Every job's record checked for secrets (§7).

## 12. Build order

1. The local journal on the phone, written by every job (all job runs go through one place: `JobScreen`
   for Parse and Save, `TaskManager` for tasks).
2. The service, with its tests, and setup steps in its README.
3. Sending from the phone (§6), with the Settings status.
4. The Drive copy (§9).
5. The import of what's on the phone (§10).
6. Daily Log reads Active Hours, and Reconcile fills it in from the journal.
7. Retire the trace files and their Drive copy once the journal has run alongside them for two weeks.

The desktop app (C++) follows the same API; its client comes after the phone's works.

## 13. Open questions

- Should the other ScratchPatch services write their own work (voice-rec transcriptions, photo-ocr parses)
  to the same journal, so one record covers a request end to end?
- Should a file a replay needs, and that isn't kept anywhere else, be stored by the journal after all?

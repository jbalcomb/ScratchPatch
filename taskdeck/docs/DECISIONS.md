# TaskDeck platform decisions

Decisions about the TaskDeck platform as a whole: the app, its plug-ins (jobs) and the services they use on the
AI Workstation. Each says what was decided, why, what was turned down, and when to look at it again. Agents
working on a plug-in may take them as direction. Newest first.

---

## A long run ends in a preview, and the save is its own button
*2026-12-24*

**Decision:** Bank → Budget has the same two buttons as Update budget: Get bank data, then Write to sheet. The
first starts a background run from the pipeline; when the task ends it leaves a `Result` (`task.result`), which the
job screen shows like any preview, with the commit button. `resume` may return a `Result` too, so a preview made
earlier is still there, ready to save, when the job opens again.

**Why:** choosing preview or write from a list came before seeing the numbers, and writing after a preview meant
another sign-in and download. The first button does store transactions, unlike other previews: storing is
repeatable and only adds what's new. What needs the user's OK is the sheet.

**Turned down:** a confirmation before the bank sign-in. The button says what it does, and a second tap follows the
run that is going.

## A job shows what it started elsewhere, live
*2026-12-24*

**Decision:** `commit` may return a `Follow` (a title and `work(task)`) instead of a message. The job screen
then replaces the preview with a background task that watches the run until it ends, saying what it is doing in
words (`Task.say`), in the notification too. `resume` returns the same for a run that is still going when the
job opens. Bank → Budget uses both. Losing the connection doesn't end it: the run is on another machine.

**Why:** after "Start bank run" the screen only said "Started", during the run and after it had failed.

**Turned down:** sending people to Home Jobs, which shows a run as of the last tap on Refresh.

## Every run is recorded in full, with its files, in one journal for every project
*2026-12-19*

**Decision**
- Every run of every ScratchPatch program writes one complete record: TaskDeck's Parses, Saves and
  background tasks, each request a workstation service handles, each scheduled job. A record holds the
  inputs, every model call with its prompt and answer, each step, the result and what was written where.
  Nothing opts out. Credentials and private fields are never recorded.
- The files a run read or wrote are part of its record, stored once by hash: without them a run can't be
  replayed.
- When one program calls another, the records are linked (a `traceparent` header), so a request is followed
  end to end.
- A record is written where the work happens first (a local SQLite journal), so a missing connection loses
  nothing. It's then sent to the journal service on the AI Workstation, which keeps records and files
  permanently. Retries can't duplicate anything: each record has an ID made where it started, each file is
  named by its hash.
- Every record and file is also copied to Google Drive, one folder per day: the off-site copy, and where an
  agent in a cloud session reads them without reaching the tailnet. Files older than 90 days move from the
  workstation to the 8 TB drive on Velociraptor, pulled by an agent there whenever it's on. Nothing expires.
- Limits protect the workstation without losing what matters: a soft limit that only starts archiving early,
  a hard limit set by the disk's free-space reserve, throttling for a runaway source only, and files from
  failed runs kept last of all.
- Details: [journal/PRD.md](../../journal/PRD.md).

**Why:** the projects are experimental and things need to be looked back at. A Daily Log's text was kept
only in the phone's run history (the newest 100 runs, a list for the screen), so when the parser turned out
to be missing Active Hours, only the logs still in that list could be read again. Why a model was skipped
wasn't kept at all. Each program recorded something different or nothing, and none kept the files.

**Turned down**
- A tab in a job's Google Sheet: it's a spreadsheet, not a log; it would cover one job, and it can't hold a
  run's events or files.
- A journal for TaskDeck only: the services do most of the work, and a request crosses several of them.
- Records without their files: a run about a photo or a recording can't be replayed without it.
- Logs kept on the device only, or copied to Drive only when the Google account is unlocked: a lost phone or a
  locked account loses them.
- OpenTelemetry with Loki/Tempo, or SigNoz: built for sampled operational telemetry rather than keeping every
  input, and many moving parts for one person. The journal uses OpenTelemetry's field names and its
  `traceparent` header so a dashboard can read it later.
- Langfuse: covers model calls only, and needs Postgres, ClickHouse and Redis.
- Sentry or GlitchTip: errors only.
- Paid cold storage (Backblaze B2, S3 Glacier): Drive's free space and three external drives cover it.
- A fixed cap on the files kept: losing the file from a run that failed costs more than the disk.
- Keeping some sources out of the Drive copy: Drive already holds more sensitive material than these records.

**Revisit:** if the journal outgrows SQLite or the workstation's disk, or if dashboards are wanted.

## Keys are stored once, by name; the AI Workstation will hold the master copy
*2026-12-08*

**Decision**
- Every secret setting names a credential (`core/credentials.py`). It's stored once under that name and
  shared by every job using it. Names are never renamed or removed, only retired to a replacement.
- A blank field never erases a key; removing one is asked for.
- Next: the AI Workstation holds the master copy of every key and setting; the phone and the desktop
  connect once, keep their own copy, and sync. An encrypted backup file in Drive (passphrase) is the manual
  way back in. Details: [CREDENTIALS.md](CREDENTIALS.md), "Plan".

**Why:** each key had to be entered on the phone and the desktop, once per job that used it, and again
whenever an agent's change lost it (stored under job and field names that changed, or erased by a blank
field saved over it).

**Turned down**
- An encrypted settings file in Drive as the main copy: syncing is manual-ish, and getting into Drive is
  itself a credential. Kept as the backup instead.
- A password manager as the source: none in use.

**Revisit:** if the workstation stops being on most of the time.

## Online checks never make you wait
*2026-12-05*

**Decision**
- **Run stays usable** while a job checks its service in the background when it opens.
- **The check has 5 seconds** (`shared/service.py`, `HEALTH_TIMEOUT`).
- **Definite failures block Run:** no such name, connection refused, a wrong address, a service that says it
  isn't ready. These come back in well under a second.
- **A service that doesn't answer in time** gets a warning, not a block: "Couldn't confirm the … is up: it didn't
  answer within 5 s. You can still run the job." The job's own requests then report whatever goes wrong.

**Why:** Nielsen's three response-time limits:
- **0.1 s** feels instant;
- **1 s** keeps the user's flow;
- **10 s** is the limit of attention, past which people need progress feedback and something else they can do.

A check that disables Run until it gives up breaks the 10-second limit on any slow network, for a check that is
only a courtesy. Source: Jakob Nielsen, *Usability Engineering* (1993), and
[Nielsen Norman Group, "Response Times: The 3 Important Limits"](https://www.nngroup.com/articles/response-times-3-important-limits/).

**Turned down**
- An 8-second check with Run disabled: the original behaviour.
- Raising it to 20 seconds (briefly on main, 2026-12-04): a longer forced wait, which treats the symptom.

**Revisit:** if people start runs that fail in ways the check would have caught. In that case, consider waiting
for the check only when Run is pressed, not when the job opens.

## Network errors say what actually failed
*2026-12-04*

**Decision:** when a service can't be reached, the message gives TaskDeck's guess about Tailscale ("this phone
isn't connected to Tailscale", "the workstation may be asleep") followed by the actual error in brackets: a
time-out, refused, a certificate problem.

**Why:** the guess alone was wrong on a new phone whose browser reached the service fine, and it hid the
real cause.

**Turned down:** only the guess (the old behaviour), or only the raw error, which loses the useful Tailscale hint.

**Added 2026-12-05: a connection the service closed mid-upload is named as such.** When a service refuses an
upload, for example as too big, it answers at once and hangs up. The phone, still sending, sees only "broken
pipe" or "connection reset", and the service's answer is lost. The message now says "The … service closed the
connection while the file was being sent: it most likely refused the upload (too big for it?), or restarted",
followed by the error (`shared/service.py`).

**Direction for plug-ins:** a plug-in that uploads should learn its service's limits before sending, for
example from `GET /api/health`, rather than rely on this message.

## TaskDeck requires All files access on Android
*2026-12-04*

**Decision**
- At startup, and whenever TaskDeck comes back to the front, it checks Android's All files access
  (`MANAGE_EXTERNAL_STORAGE`).
- While it's off, a screen covers the app with **Allow file access** until it's on (`ui/file_access_gate.py`).
- An APK too old to ask can pass the screen for the session.

**Why:** without it, Android hides the files other apps saved, such as a PDF the browser downloaded, from every
job's Browse. The folders just look empty, with no reason given. Most plug-ins read or write the user's files.

**Turned down**
- Asking only in the plug-ins that need it. That was the old way: only Extract archive asked, and Browse
  everywhere else silently showed empty folders.
- Android's system file picker. It works without the permission, but it hands over copies rather than paths,
  and plug-ins also need to write.

**Revisit:** if a store policy or a new Android version restricts the permission.

## One client for workstation services; waits are cancellable
*2026-11-15*

**Decision**
- Plug-ins that call a JSON service on the AI Workstation use `shared/service.py`'s `Service`. It covers the
  request, its errors, the checks of the service-URL setting, and `GET /api/health`.
- Any waiting or polling uses `ctx.sleep(seconds)`, which stops at once on Cancel.

**Why:** the PDF Parser and Photo OCR plug-ins had about 50 identical lines each, and the same hand-written
wait loop.

**Turned down:** sharing code between the workstation services themselves (budget, photo-ocr, voice-rec,
pdf-parser), for example one llama.cpp client.
- The repo keeps each in its own self-contained folder, and each Docker build sees only its own folder.
- Each copy is small, and they've drifted for good reasons.

**Revisit:** when a fifth service needs a model client. `pdf-parser/vision.py` is the best base: it checks for
the mmproj and stops asking after repeated failures.

## Heavy work runs on the workstation; the phone sends and shows
*2026-11-07*

**Decision**
- Plug-ins whose work needs models or real computing (PDF parsing, OCR, vision, transcription) run it in a
  service on the AI Workstation.
- The plug-in sends the input, waits (cancellably), and shows a summary with links to the full result on the
  service.
- Each service listens on `localhost` only, on its own port. It's reached from devices through Tailscale Serve
  on the workstation's name, one HTTPS port per service (`https://imustai.<tailnet>.ts.net:<port>`; see the repo
  README for the ports in use). Tailscale Services don't work there: the workstation isn't a tagged node.

**Why:** the phone has neither the models nor the power, and results like a parsed PDF's bundle are bigger than
a phone screen anyway.

**Revisit:** when a job is small enough to run on the phone itself.

## A job can clear its inputs after a successful save
*2026-12-05*

**Decision:** a plug-in sets `clear_after_commit = True` when its inputs are used up once saved. After a
successful commit the job screen clears them and shows the save message. Off by default. Daily Log to Sheet
turns it on.

**Why:** once a day's log is saved it's done with; the next one should start in an empty box.

**Turned down:** clearing after every job. For most jobs the inputs are worth keeping, for example to run
again with one change.

## A job can offer the next job after a successful save
*2026-12-08*

**Decision:** a plug-in names `after_commit_job`. After a successful commit the job screen shows a button with
that job's title; it opens the job and runs it (after the fingerprint, if its credentials are locked). Upload
bank exports offers Update budget.

**Why:** updating the budget is the next step after an upload, but it's a separate job with its own preview and
Write to sheet.

**Turned down:** running Update budget automatically after the upload.

## Fields can share a box; a run can fill in the form
*2026-12-08*

**Decision:**
- Fields next to each other with the same `Field.group` are shown in one box headed by the group's name. A
  FILES field in the group takes files given to the whole box: its Add files on the phone, a drop anywhere on
  it on the desktop. Upload bank exports puts Daily, Bills, Save and the unsorted downloads in "Bank exports".
- `Result.inputs` is inputs the run worked out, which the screen puts back in the form without making the
  preview stale. Upload bank exports' check moves each download to its account's row.

**Why:** three account fields and a separate field for downloads of any account read as two ways to do one
thing. One box that takes all three downloads, and shows where each went, is the one way.

## Dropping files can run a job, and save it
*2026-12-08*

**Decision:** a plug-in sets `on_drop`: `"run"` runs it when files are dropped on it (TaskDeck Desktop; the phone
has no drag and drop); `"commit"` also saves the preview without the commit button when it has something to save
(a payload). Upload bank exports uses `"commit"`: dropping the downloads checks them and, when they all fit,
uploads them. Off by default. A drop is the decision to upload; Browse and typing still wait for Check files and
Upload.

**Why:** after dropping all three downloads nothing happened and nothing said what to do next. The check is the
safety: a batch that doesn't fit stores nothing.

**Turned down:** uploading after Browse or typing, where the form may still be half filled.

---

## Decisions made for the Daily Log plug-in

### Recorded values and estimates live in separate tabs
*2026-12-05*

**Decision**
- The **Database** tab (renamed from Sheet1) holds only recorded values and columns calculated from them.
- The **Estimated** tab is rebuilt from it by the reconcile job, with gaps filled from the Database's own
  typical values (medians) and each estimate marked.

**Why:** estimates mixed into the recorded data can't be told apart later, and would feed into the next
estimates. A tab that is always rebuilt also improves its older estimates as more days are logged.

**Turned down**
- An "Estimated" column in the one tab: the estimated values would still sit among the recorded ones.
- Adding only new rows to the Estimated tab: older rows would keep estimates made from less data, and
  wouldn't pick up corrections to the Database.

**Revisit:** if the Estimated tab needs anything typed by hand (it's overwritten each time).

### A day off is decided by a rule, not a model
*2026-12-05*

**Decision:** a log that is only a date and `Off` (e.g. `12/3 Off`) becomes a row with that date and `-` in
every other column, without asking a model (`record.day_off_record`). `Off` is the only keyword.

**Why:** a day off has nothing to parse. A rule gives the same answer every time, at once, and works with no
model reachable.

**Turned down:** other words for a day off. One word is easy to remember.

### Several days in one paste are separated by a blank line
*2026-12-05*

**Decision:** a blank line starts a new day only when the next line begins with a date
(`record.split_logs`). Each day is previewed, and the days are saved in order. If a save needs your OK
(the date already has a row with other values), it stops there, says what's already saved, and the button
replaces that row and saves the rest.

**Why:** Enter twice is the easiest separator to type on a phone. Requiring a date after it keeps a blank
line inside one day's log from splitting it.

**Turned down:** a `---` line between days: harder to type, and an extra convention to remember.

### Busy Gemini models are skipped, not waited for
*2026-12-05*

**Decision:** every model but the last gets one try, fails at once on a busy answer (429/5xx), and waits at
most 15 s. Only the last model retries and waits 30 s (`extract.BUSY_GEMINI_TIMEOUT`,
`llm.chat_json(retry_busy=...)`).

**Why:** `gemini-flash-latest` took about 30 s to answer 503 "high demand", then was retried, so the
fallback looked broken. `gemini-flash-lite-latest`, tried next, answers in about 1 s.

**Revisit:** if Flash-Lite's parses turn out worse than Flash's on real logs.

### A split day is one row per session, and the break doesn't count
*2026-12-18*

**Decision:** a day with a break (offline, then back online later) is saved as one row per session,
numbered in a Session column (Q). The break is left out: session 1 ends at its offline time and range, and
session 2 starts at its back-online time and range; the times at the break are `-`. Batches, orders and
earnings go on the last session's row, `-` on the others. The Report counts a split day as one day.

**Why:** what happens during a break could be anything, anywhere, so its miles and time say nothing about
the work. Instacart's report is for the whole day and doesn't split by session, and splitting the totals by
hand isn't going to happen.

### A day's values are sanity-checked before the log is thrown away, and again across the sheet
*2026-12-21*

**Decision**
- Every parsed log is checked: the weekday against the date, times in order, minutes from leaving to going
  online, miles per hour worked, Active Hours not over online hours, orders not fewer than batches, earnings
  per order, and fill-ups that make sense (the range goes up, no more than a full tank, not bought above
  about 120 of range). With the car's mpg set, a gas line's amount is checked against the range it added.
- Across days: the range can't go up between one shift's end and the next shift's start unless gas was
  bought in between, and can't drop by more than about 100 a day between shifts. The check is skipped when a
  date in between has no row.
- Gas bought outside a shift is logged ("Gas before shift at 44, filled to 142, $11.03") and kept in two
  columns, R and S, which don't count toward Miles Driven. `-` there means gas was bought but its readings
  aren't known.
- They run in the preview (default limits: parsing doesn't read the sheet), at Save (against the day before
  and after in the sheet, with limits learned from it; it asks only about what the preview didn't show), and
  in Reconcile over the whole sheet.
- Limits come from the driver's own days once there are 15 days with a value; defaults until then. Each is
  a 99% prediction interval worked out on the log scale with Student's t (exp(mean ± t·sd·√(1 + 1/n))).
  Backtested on the sheet: learned from 15 random days it flagged 0–3% of the rest (worst draws 3–6%,
  real errors included); the first version, the 2nd–98th percentile widened by 20%, flagged up to 11%. Miles per active hour waits for 20 days with Active Hours. The
  between-shifts limit only widens its default (most days use nothing between shifts).
- They only warn. "Save anyway" saves.

**Why:** working back through the September and October rows by hand turned up a day's mileage on the next
day's row, a log dated Sunday the 14th (a Monday), $4,269 that was $42.69, and a 9/15 with 25 miles in four
hours that needed an unlogged fill-up to make sense. Each was easy to see in the numbers and impossible to
fix once the log had been deleted.

**Turned down**
- Fixed limits: they'd be wrong for a different car or area, and wouldn't follow the driver's habits.
- Blocking a save: a long rural batch can be real.
- Off-shift gas in the Gas At / Post-Gas columns: those count toward Miles Driven.
- Reading the sheet while parsing: parsing stays offline and side-effect free; Save reads it anyway.

**Revisit:** when there are enough days with Active Hours to make miles per active hour the main check.

---

## Decisions made for the PDF Parser plug-in

These came up while building PDF Parser. They're recorded here because they set direction for how plug-ins
treat models and human checking.

### The vision model can never fail a parse
*2026-11-08*

**Decision**
- If the vision model is down or can't take images, parsing carries on. Each PDF stops asking after 3 failed
  requests in a row, after 5 minutes of failed requests, or at once if the model says it can't take images.
- Images it would have checked go to review only when tier-1 checks found a hard problem.
- Every request is logged, and `parse_pdf.py --stats` measures how much the model was actually needed.

**Why:** measure first. On the first manual, the model mostly cleared images that tier-1 checks had flagged for
low OCR confidence.

**Turned down:** failing the parse, or the whole service, when the model isn't there.

**Revisit:** once `--stats` covers a varied set of PDFs.

### Everything the vision model decides is checked by a person
*2026-11-14*

**Decision**
- Every vision-model output (image verdicts, text re-reads) is in a required review queue.
- Reviews go through the service, on the tailnet.
- A second review that disagrees makes the element disputed until a third reviewer settles it.
- Outside access for invited reviewers (Cloudflare Tunnel and Access) is the final phase.
- Full design: `pdf-parser/REVIEW_SPEC.md`.

**Why:** the parser's own confidence can't be trusted. Tesseract read "Building Asn Army" at 77%, and the vision
model gives no confidence at all.

**Turned down**
- Scoring the tools against the text layer: a tool benchmark, not a check that this PDF's parse is correct.
- Hosting reviews on GitHub Pages: it would publish the documents, and this repository is public.

### PyMuPDF is pinned
*2026-11-15*

**Decision:** `pymupdf==2.1`.

**Why:** its table finder, together with the `pymupdf-layout` model that 2.x pulls in, decides which tables are
found. On the manual it found the four borderless tables, and none of the junk "tables" the classic finder
reports on title pages. A new version can change results without anyone noticing.

**Revisit:** upgrade on purpose, and compare a few real PDFs before and after.

### Rotated pages are read in their own coordinates
*2026-11-14*

**Decision**
- Text and images on a rotated page are read as stored. Tables are read from an unrotated copy of the page.
- Every box is then converted to the page as displayed.

**Why:** PyMuPDF's `remove_rotation()` drops the CropBox. The manual's trimmed pages then came out as the whole
print sheet, with the printer's slug line in the text.

**Turned down:** `remove_rotation()`.

## 2026-12-08: Keys service on the workstation (credentials stage 2)

* **Its own small service** (`taskdeck-keys/`, stdlib only, `localhost:8102`, Tailscale Serve `:8449`), not
  a part of home-runner or budget: it holds every key, so it stays small and has nothing else to break.
* **A token per device, from a one-time code** run on the workstation, rather than relying on Tailscale
  identity: the code proves you're at the workstation, and a lost phone is revoked on its own. Only a hash
  of each token is stored; five wrong codes cancel every open code.
* **Revisions and refusal, not last-writer-wins.** Every change says which revision it was based on; a stale
  one gets 409 with the workstation's value, and the device asks. A blank value is refused by the service,
  and a missing key on a device is never sent as a removal (Android erasing the vault must not spread).
* **Not encrypted at rest on the workstation.** The key would sit on the same disk; file permissions are the
  same protection `~/.config/secrets.env` has. The passphrase-encrypted backup (stage 3) is the copy that
  leaves the machine.
* **The phone syncs credentials only, for now.** The service accepts job settings too; syncing them waits
  until the credentials part has been used for a while.


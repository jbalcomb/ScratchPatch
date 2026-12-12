# TaskDeck

A general-purpose Android app (Python + [Flet](https://flet.dev)) that gives every kind of job one consistent,
easy-to-navigate interface. Each job is a **plugin**, each plugin runs as a **pipeline** of steps, and an ongoing
**plugin review** looks for shared code and pipeline patterns to pull into common modules.

![Home with pinned tiles, the command palette, and a job result](docs/screenshots.png)

> **Note for agents and sessions working here (2026-12-12): every current key is temporary.** The keys in use
> today (the Google service-account key, Gemini, the AI Workstation's model key, OAuth client secrets, tokens)
> will be removed from the shared secrets (the platform registry doc, pasted notes) once TaskDeck switches over to
> the keys service ([docs/CREDENTIALS.md](docs/CREDENTIALS.md), [taskdeck-keys/](../taskdeck-keys/)), and every
> one of them will be replaced with a new key. That includes the keys in `~/.config/secrets.env` on the workstation,
> which are replaced in place rather than removed, since the services there read them from it. So: don't copy a
> key into code, tests, docs, commits or another doc; don't depend on any key's value; read keys only through their named credentials, so that swapping one is just
> entering the new key once.

## Navigation at a glance

| Where | What it does |
|---|---|
| **Search pill / FAB / Ctrl+K** | Opens the **command palette**: fuzzy search over every job, job preset and action. `>` limits to actions, `@` to jobs. Arrow keys and Enter work with a keyboard; frequently used items rise to the top. |
| **Home** | **Pinned** tiles (Windows 11 start-menu style). Tap to open; long-press to reorder or unpin. Below them, **Recent** jobs with their last result. |
| **All jobs** | Every installed job, grouped by category, with a pin toggle on each. |
| **History** | Every run with its outcome. Tap one to reopen the job with the same inputs. |
| **Settings** | Theme (system/light/dark) and the list of keyboard shortcuts. |

On Android, TaskDeck requires **All files access**. Without it, Android hides the files other apps saved, like a
PDF your browser downloaded, from every job's Browse. When it's off, at startup or when you come back to the
app, a screen covers TaskDeck with an **Allow file access** button until it's on.

Every job screen has the same layout: a form generated from the plugin's fields, **Run**, live step-by-step
progress, the result with **Copy**, and an expandable **Pipeline** panel that shows each step, its stage and
its timing.

## Run it

```bash
python -m venv .venv && . .venv/bin/activate
pip install --upgrade pip        # 25.1 or newer, for --group
pip install -e . --group dev    # everything in pyproject.toml: the app's packages, plus flet[all], pytest
flet run src/main.py            # desktop window
flet run --web src/main.py      # browser
pytest                          # tests
```

Install from `pyproject.toml` like this, not with a hand-written `pip install` list: the app's packages
(recorder, vault, permissions…) are listed only there, and tests that need a missing one fail or skip.

## Build the Android APK

`flet build` needs the Flutter SDK and the Android SDK ([Flet publishing guide](https://flet.dev/docs/publish/android)):

```bash
flet build apk      # or: flet build aab  (for the Play Store)
```

App metadata (package id, product name) is in `pyproject.toml` under `[tool.flet]`. On the device, state is
stored as JSON in the app's private storage (`FLET_APP_STORAGE_DATA`).

## Jobs

| Job | Notes |
|---|---|
| **Extract archive** | Unpack zip, 7z, RAR, tar and gz (password-protected too) into a folder on the phone, in the background. Needs the APK with file access. [docs/jobs/extract_archive_SPEC.md](docs/jobs/extract_archive_SPEC.md). |
| **Parse executable** | Split a DOS or Windows .exe (MZ, PE, NE, LE; DOS/4G-bound programs; Watcom debug info decoded into a markdown file) into small text files an AI agent can walk or search: summary and layout, metadata, headers, hex chunks, strings; with supporting DLLs side by side and an import → export cross-reference. Optionally mirrored to Google Drive. [docs/jobs/exe_parse.md](docs/jobs/exe_parse.md). |
| **Parse DLL** | The same for .dll and other libraries, with the exports table (ordinal, name, address, chunk file; forwarders; 16-bit NE too). Shares Parse executable's Drive folder. [docs/jobs/dll_parse.md](docs/jobs/dll_parse.md). |
| **Voice notes** | Record on the phone; history with recorded and transcribed times; the AI Workstation transcribes, categorizes and archives (Postgres, Obsidian, knowledge graph). Wi-Fi only per stage, with a per-note override. Needs the newest APK and the workstation set up: [docs/jobs/voice_rec.md](docs/jobs/voice_rec.md). |
| **Save web page** | Save a page as it looks (MHTML/PDF) into a folder on your storage machine, through its chromers daemon over Tailscale. Setup: [docs/jobs/save_page.md](docs/jobs/save_page.md). |
| **Daily Log to Sheet** | Paste a delivery log → local AI extracts it → preview → append to Google Sheets. Needs setup: [docs/jobs/daily_log.md](docs/jobs/daily_log.md). |
| **Home Jobs**, **Discord: Capture Channel** | Start jobs on the workstation and follow them: pick a Discord channel by name, see how much is captured, start a full-history or new-messages capture, then watch its log or cancel it. Needs [Home Runner](../home-runner/) on the workstation, reachable over Tailscale. |
| **Send to Devices** | Send text to your other devices through [Courier](../CrossMess/): `clip` puts it on their clipboards, `agent-inbox` notifies; each device's own policy decides. Signed on the phone (pure-Python Ed25519), never kept in run history. Setup: on the gateway machine, `python -m crossmess add-sender phone --kind human --channels clip,agent-inbox --paste-string`, then paste the line it prints into the job's settings. |
| **Update budget** | The budget sheet's SnapShot tab against the bank transactions from the budget service, in one run: TimeLine and Projected (day-by-day balances through next month), ThisWeek, and every month reconciled (bills paid or missing, spending week by week and not on the list). [docs/jobs/budget.md](docs/jobs/budget.md). |
| **Upload bank exports** | Bank of America CSV downloads to the budget service: each file's account worked out from its running balance, all stored or none, then an **Update budget** button. [docs/jobs/budget.md](docs/jobs/budget.md). |
| **Photo OCR**: Receipt capture, Review queue, Unmatched items, Product photo, Shopping list, Reconciliation | Phone side of the photo OCR service on the AI Workstation, over Tailscale: send receipt and product photos, see what needs checking, accept product matches, the shopping list, and bank reconciliation against the budget store. Needs the service URL: [docs/jobs/photo_ocr.md](docs/jobs/photo_ocr.md). |
| **PDF Parser**, PDF Parser jobs | Send a PDF to the PDF parser service on the AI Workstation; get its text, tables, images and OCR as a folder with a manifest, and a summary (pages, tables, images kept and to review), with links to the files, the review page and the .zip. **PDF Parser jobs** lists the latest jobs with the same links. Needs the service: [docs/jobs/pdf_parser.md](docs/jobs/pdf_parser.md). |
| **Playlist recording** | Send a screen recording of a Spotify or YouTube list to the recommender on the AI Workstation, which reads the songs off it (ffmpeg, tesseract); the list comes back, with a TSV saved beside the video and in Google Drive. No upload limit to fit. Needs the screens service: [docs/jobs/playlist_recording.md](docs/jobs/playlist_recording.md). |
| Text Statistics, Case Converter, Hash / Checksum, JSON Formatter, Unit Converter, Tip & Split | Offline examples of the plugin pattern. |

Jobs can have **settings** (tune icon on the job screen, or *Settings → Job settings*) and a **two-step run**:
the first button builds a preview without side effects, and a second button commits it.

## Add a job

```bash
python tools/new_job.py word_freq "Word Frequency" --category Text
```

This creates `src/taskdeck/jobs/word_freq/__init__.py`. Fill in the fields and steps, add tags, then run
`python -m taskdeck.review`. The job appears in All jobs and the palette automatically. See
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the plugin contract.

Planned work: [TODO.md](TODO.md). Decisions about the platform, its plug-ins and their workstation services, with
the reasons: [docs/DECISIONS.md](docs/DECISIONS.md).

Saving to Google Drive needs a one-time setup: [docs/GOOGLE_DRIVE_SETUP.md](docs/GOOGLE_DRIVE_SETUP.md).
Jobs that copy files are either a one-time copy of a fixed snapshot or an ongoing sync, and that decides what
happens to files already there: [docs/JOB_KINDS.md](docs/JOB_KINDS.md).

Credentials (settings marked `secret=True`) are kept in a vault your fingerprint unlocks: see
[docs/CREDENTIALS.md](docs/CREDENTIALS.md).

## Layout

```
src/
  main.py                  Flet entry point
  taskdeck/
    core/                  UI-agnostic: plugin contract, pipeline, commands + fuzzy search, favorites, storage
    shared/                steps and helpers extracted from jobs (grows through the plugin review)
    jobs/                  one sub-package per job plugin (auto-discovered)
    review/                commonality analyzer: python -m taskdeck.review
    ui/                    Flet screens; the only package that imports flet
tests/                     pytest suite (core, jobs, palette ranking, review)
tools/new_job.py           job scaffold
docs/                      architecture and plugin-review process
```

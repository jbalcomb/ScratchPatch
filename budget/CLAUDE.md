# Budget: briefing for Claude Code

The budget system for James has three parts. This file covers how they fit together, and how its TaskDeck
jobs work on the shared platform, the phone app and the desktop app.

| Part | Where | Runs on |
|---|---|---|
| Budget service: Bank of America CSV exports into SQLite, categorized by `rules.txt` | `budget/` (this folder) | Docker on the AI Workstation, `https://budget.tailc54221.ts.net` (Tailscale only) |
| TaskDeck jobs **Update budget** (`budget_reconcile`) and **Upload bank exports** (`budget_upload`) | `taskdeck/src/taskdeck/jobs/budget/` | TaskDeck Mobile (Android) and TaskDeck Desktop (Windows) |
| The budget sheet "Budget-2026-TimeLine" | Google Sheets, ID `1qVRjt1BA1VpbfzYN8dxxiJA8cziUkX6baMXHa0bm8fY` | written by Update budget |

* **The design doc** is BudgetManagerGoogleSheetDesign, ID `18WxRvFyPjC2ntha6dtzawWfsB0u2bdpZcJGhgQHLjTY`.
  * Part 1 is the sheet and Part 2 is the Update budget job.
  * It also has the Wednesday process and a dated Decisions log.
  * Keep it in step with the code, and add a Decisions line for each decision James makes.
* **Job docs:** `taskdeck/docs/jobs/budget.md`.
* **Service docs:** `README.md` and `PLAN.md` here (PLAN has Done and Next).

## The flow (Wednesday)

1. **Download.** James downloads the three exports (Daily, Bills, Save). They keep the bank's name `stmt.csv`, with a number suffix added by hand.
2. **Upload bank exports.**
   * The downloads go in one **Bank exports** box (Daily, Bills, Save rows; `Field.group`).
   * **Check files** does a dry run: the service says which account each file is, and stores nothing. Each
     file moves to its account's row (`Result.inputs`).
   * **Upload** stores the batch, or none of it.
   * On the desktop, dropping the files on the box does both: Check files, then Upload when every file fits
     (`on_drop = "commit"`).
   * An **Update budget** button follows (`after_commit_job`).
3. **Update budget.** It reads the sheet and the service feed (`GET /api/transactions`), shows a preview, and
   **Write to sheet** writes TimeLine, Projected, ThisWeek and Reconcile (auto).

## Service (`budget.py`, `web.py`)

* **Stdlib only, Python 3.10+.** `web.py` is a `ThreadingHTTPServer` that also runs the drop-folder watcher.
* **Endpoints:**
  * `/` is the upload page: one file at a time, account picked, 409 then "store anyway".
  * `POST /upload` is that page's endpoint.
  * `POST /api/upload` takes a JSON batch: `files[{name, data` (base64)`, account|null}], force, dry_run`. It returns `{ok, results}`, with 409 when not ok.
  * `GET /api/transactions` is the feed.
* **Account matching (`identify`)** uses the stored running balance (`balance_problem`). The file name hint (`daily/checking/chk`, `bill`, `sav`) only breaks a tie between accounts that fit.
  * An account with nothing stored fits any file.
  * Internal names are `checking/bills/savings`. The sheet and the jobs say Daily/Bills/Save (`data.ACCOUNT_LABELS`).
* **Empty exports** are BofA's short text, with no date in it. `is_empty_export` acknowledges them and stores nothing.
  * James has no sample file, and the text says only that there were no transactions.
  * Don't invent a date or any other content for it.
* **`matches.log`** (next to the store) gets one JSON line per file per check or upload. James wants every
  matching decision and failure kept, to judge later whether the process should change (PLAN.md, Next).
* **Deploying:** after changing the service, the workstation needs `git pull && docker compose up -d --build`. Say so.
* **Tests:** `cd budget && python -m pytest -q tests`. They use made-up rows only: never commit real bank exports. `*.db`
  and `rules_suggested.txt` are gitignored.

## TaskDeck platform (shared by both apps): `taskdeck/src/taskdeck/core/`

* **A job is a `JobPlugin`** (`core/plugin.py`). Its parts:
  * `fields` (`Field.text/file/files/toggle/...`, `extensions` for file fields)
  * `settings`
  * `build_pipeline()`: steps by `Stage` VALIDATE/PREPARE/EXECUTE/PRESENT, set with `@step`, writing `ctx.result = Result(...)`
* **Two-phase jobs:** the pipeline has no side effects. `Result.payload` goes to `commit(payload, settings)` once
  James taps the `commit_label` button. Raise `StepError` with a message a person can read.
* **`settings_from`:** both budget jobs use `budget_reconcile`'s settings. That's why opening Upload on the phone can ask for
  the fingerprint: the shared settings hold the Google key.
* **`check_ready`** (offline) and **`check_ready_online`** (network, never blocks Run).
* **Class flags:**
  * `clear_after_commit` empties the inputs after a commit.
  * `after_commit_job` offers a button that opens and runs another job after a successful commit. It was added for this work; see `taskdeck/docs/DECISIONS.md`.
  * `on_drop` (`"run"`/`"commit"`): files dropped on the job on the desktop run it, and with `"commit"` save it when it can.
* **`Field.group`** puts neighbouring fields in one box; a FILES field in it takes files given to the box.
  **`Result.inputs`** puts inputs the run worked out back in the form.
* **Registration:** `PLUGINS` in the job package's `__init__.py`. A new job id goes in `BUILTIN` in
  `taskdeck/tests/test_plugins.py`, and must pass `python -m taskdeck.review --strict` (plugin hygiene).
* **Network:** `taskdeck.shared.http` (`get_json`, `post_json`, `HttpError` with `.status` and `.body`). Find the
  service with `data.service_url(settings["budget_url"])`.

## TaskDeck Mobile (Android, Flet 1.0.4): `taskdeck/src/taskdeck/ui/`

* **Job screen:** `ui/job_view.py` (`JobScreen`: run, commit, readiness). `ui/app.py` `open_job(job_id, preset, run=False)`.
* **File fields** use TaskDeck's own `FileBrowser`, which gives real paths (the app has All files access). Flet has no OS drag
  and drop, and the phone doesn't need it.
* **Shipping:** a push to `main` that touches `taskdeck/src/**` publishes a **live update to the phone** (`taskdeck-ota.yml`)
  once its tests pass. James uses the phone daily, so run the full tests first.
  * Changing Flet, native code, permissions or dependencies needs a new APK (`taskdeck/docs/UPDATES.md`).
* **Tests:**
  * `cd taskdeck && python -m pytest -q` (about 2.5 min; needs `pillow`).
  * `PYTHONPATH=src python -m taskdeck.review --strict`.
  * `tests/test_job_screen.py` fakes the plugin with a `SimpleNamespace`, so read new plugin attributes in the UI with `getattr(..., default)`.

## TaskDeck Desktop (Windows): `taskdeck-desktop/`

* **Not Flet.** It's native C++20 (Dear ImGui, Win32, D3D11). The phone's Python jobs run in a child process,
  `python/taskdeck_host.py`, which speaks JSON over stdin/stdout. Read `taskdeck-desktop/CLAUDE.md`, which has its own rules.
* **Job attributes:** the host sends what the C++ side needs (`job_json`). A new job attribute needs adding in three places:
  * `job_json` in the host
  * `JobSpec` and `parse_job` in `src/shell.*`
  * the drawing code
  * Then keep `python/tests` passing: `TASKDECK_SRC=../taskdeck/src python -m unittest discover -s python/tests`.
* **File fields:** the Windows picker, plus files dragged from Explorer (OLE: `DropTarget` in `main.cpp`;
  `Shell::drag_over`, `drop_files` and `take_drop` in `shell.cpp`). The field or box under the cursor lights up
  while files are dragged over it.
  * A file dropped on a field goes into that field.
  * A file dropped on a field group's box goes into the box's multi-file field.
  * A file dropped anywhere else on the job goes into its first multi-file field.
  * Then a job with `on_drop` runs (and commits).
* **Building:** it can't be built in a Linux cloud session (MSVC). Push to the work branch and check that the `windows` check run
  (`taskdeck-desktop-ci.yml`, on any branch) passes before anything reaches `main`.
  * A push to `main` publishes a desktop release that installed copies offer as an update (`taskdeck-desktop-release.yml`).
  * Changes to the phone's jobs ship with the desktop app too.

## Working with James

* **Branches:** develop on the session's branch, then merge `origin/main` and push to both the branch and `main` (his standing preference).
  The exception is untested desktop C++: wait for the Windows CI build first.
* **Take his statements at face value.** Don't invent alternatives that contradict what he said, or hypotheticals he didn't ask for, and don't over-explain the
  obvious.
* **The least useful information goes last** (columns, tables).
* **TimeLine:**
  * Typed balances on TimeLine come from the bank's screen, not formulas. Total is `=SUM(F:I)`.
  * Update budget must refuse to write when TimeLine's header has changed.
* **Secrets:** never ask for or paste tokens in chat. Keys live in `~/.config/secrets.env` or the environment settings. No model names in commits.

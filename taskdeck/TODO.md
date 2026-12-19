# TaskDeck to-do

## Keep long jobs running in the background

Context: Android limits network and CPU for apps in the background (battery optimization, Data Saver,
phone makers' own power managers). It cut TaskDeck's network while the user was approving the Google
sign-in in the browser, and it can stall long Google Drive uploads if TaskDeck isn't on screen. The
sign-in now retries through it; these make it much less likely to happen at all.

- [x] **Battery exemption**: asked the first time a task runs; also Settings → Background work.
- [ ] **Background data usage** ("Allow background data usage" under TaskDeck's app info → Mobile data).
      Apps can't turn it on or prompt for it; only the user can.
      * Add a button that opens TaskDeck's app-info page: `PermissionHandler().open_app_settings()`.
      * Say what to switch on; mention it only matters on mobile data and with Data Saver on.
- [x] **Foreground service** while tasks run: `native/background` (taskdeck-background extension, Java
      `TaskService`), driven by `taskdeck.ui.background`. Ongoing notification with progress; a "finished"
      notification when TaskDeck isn't on screen.
      * Not done yet: a Cancel button in the notification (cancel from TaskDeck for now).

## Other open items (details in the linked docs)

- [ ] Slow or stalling Drive uploads: analyse the task traces (`docs/DIAGNOSTICS.md`).

- [ ] Parse executable: DOS executables with overlays, and Master of Magic (MAGIC.EXE, WIZARDS.EXE) as the
      test target (needs the two files and the segment list from the existing disassembly):
      `docs/jobs/exe_parse.md`, Future.
- [ ] 16-bit DLLs (and their cross-reference); full C++ names: `docs/jobs/dll_parse.md`, Future.

- [ ] Dropbox as an Extract Archive destination (Full Dropbox): `docs/jobs/extract_archive_SPEC.md`, step 3.
- [ ] Full Google Drive browsing (native Google Sign-In + Google review): same spec, §1.4, "planned (b)".
- [ ] Fingerprint lock design: keep the vault always on and make only the fingerprint check optional
      (discussed, not decided): `docs/CREDENTIALS.md`.
- [ ] Daily Log: Google sign-in on the phone instead of the service-account key ("option C"):
      `docs/jobs/daily_log.md`, Security note.
- [ ] Daily Log: **weekly check against Instacart's Earnings screen.** Tips and promotions arrive after the
      day is logged, so the logged earnings run a little low (on 2026-12-06 five of 14 weeks were short:
      a $16 promotion and late tips, plus one mistyped digit, $170.82 for $180.82).
      * Input: a screenshot (or several) of a week's detail screen: the week, its total, and Daily earnings.
        Read it on the phone or the AI Workstation, as Photo OCR does.
      * Compare each day with the Database tab and preview the days that differ (log vs. app, and the
        week's total); **Update** writes the app's amounts, after a backup like Reconcile.
      * The week screen also has Active hours and Batches for the week: worth showing next to the log's.
      * Weeks are Monday to Sunday, as in the app.

# Credentials

> **Note for agents and sessions working here (2026-12-12): every current key is temporary.** The keys in use
> today (the Google service-account key, Gemini, the AI Workstation's model key, OAuth client secrets, tokens)
> will be removed from the shared secrets (the platform registry doc, pasted notes) once TaskDeck switches over to
> the keys service (below, and [taskdeck-keys/](../../taskdeck-keys/)), and every
> one of them will be replaced with a new key. That includes the keys in `~/.config/secrets.env` on the workstation,
> which are replaced in place rather than removed, since the services there read them from it. So: don't copy a
> key into code, tests, docs, commits or another doc; don't depend on any key's value; read keys only through their named credentials, so that swapping one is just
> entering the new key once.

Every job setting marked `secret=True` (API keys, the Google service-account key, ...) is a credential.

* **Each key is stored once, under a fixed name, and shared** by every job that uses it (below, "Named
  credentials"). Daily Log and Budget use one copy of the Google key.
* On the phone, a **vault** your **fingerprint** unlocks can keep them out of `state.json` (below).
* **Planned:** one copy of every key on the AI Workstation, which the phone and TaskDeck Desktop fetch and
  keep a copy of, with an encrypted backup file as the way back in (below, "Plan").

## Named credentials (2026-12-08)

A plug-in names the credential on its secret setting:

```python
Field.text("service_account_json", "Google service account key (JSON)", secret=True, importable=True,
           credential="google_service_account")
```

The names are listed in `src/taskdeck/core/credentials.py` (`CREDENTIALS`). The key is stored as
`credential:<name>`: in the vault, or in `state.json` under `"credentials"` with the vault off. It is not
stored under the job or the field name, so renaming either can't lose it.

**Rules for plug-ins and for agents changing them** (`tests/test_credentials.py` fails otherwise):

* Every secret setting names a credential from `CREDENTIALS`. Reuse a name when it's the same key (the
  Google service account, the Gemini key); add a name for a new kind of key, and add it to the test's
  `EVER_SHIPPED` too.
* **Never rename or delete a name.** To replace one, move it to `RETIRED` with its replacement: its stored
  value moves to the new name the next time the app starts (or the vault is unlocked).
* Changing a job id or a setting's field name is safe: the credential name is what's stored.

**Behaviour:**

* **A blank field never erases a key.** Emptying a key field and saving asks: **Keep it** or **Remove**
  (naming the other jobs that use it). **Reset to defaults** leaves keys alone. (The connected accounts'
  tokens still clear on a blank: that's how signing out works.)
* The settings screen says which other jobs share a key: "Shared with Budget: changing it here changes it
  there too."
* **Moving the old per-job copies** (keys saved before 2026-12-08, as `settings:<job>:<field>` in the vault
  or in the job's settings in `state.json`): when all the jobs' copies of one key match, they become the one
  shared copy (saved first, the old ones removed after). When they **differ**, nothing is merged or switched:
  each job keeps using its own copy, and its settings screen says so, until a key is saved in one of them,
  which becomes the shared one.

**Optional, off by default**: Settings → Credentials → **Fingerprint lock**. Turning it on asks for the
fingerprint and moves the credentials in; turning it off asks for the fingerprint too and moves them back
into `state.json`. Exception to the default: if the vault already holds credentials (moved in before the
switch existed), it stays on until switched off.

## The fingerprint vault (phone)

### How it works

* **Storage**: [flet-secure-storage](https://pypi.org/project/flet-secure-storage/) with
  `enforce_biometrics=True` and the AES-GCM key cipher. The AES key lives in the Android keystore
  (hardware-backed on most phones) and is created with "user authentication required", so Android only
  lets the app use it after a fingerprint or the phone PIN. Without one, the stored data can't be decrypted,
  not even from a backup or by another app.
* **Unlock**: the first time a job that needs credentials is opened (or its settings), Android shows its
  fingerprint prompt. After that the credentials are served from memory. A job needs credentials in two
  ways:
  * its own settings marked `secret=True` (e.g. Daily Log's key): asked when the job **opens**;
  * an **account** it signs in with (the Google account for Drive), declared with `JobPlugin.accounts`:
    asked when **Run** is pressed, and only if that run uses it (e.g. Parse executable with *Push to Google
    Drive* on). A job using an account must declare it, or a locked vault just looks like "not connected".
* **Lock**: after 5 minutes in the background, or **Lock now** (Settings tab, or "Lock credentials" in the
  palette). Unlocking again asks for the fingerprint
  ([flet-local-auth](https://pypi.org/project/flet-local-auth/)). Closing the app locks too.
* **Jobs without credentials** never ask.
* **Moving in**: credentials saved before the vault existed are moved into it after the first unlock
  (written to the vault first, then deleted from `state.json`).

Code: `taskdeck.core.secrets` (the vault, platform-independent) and `taskdeck.ui.vault_backend` (Android).
The host routes settings through it: `TaskDeckApp.job_settings()` / `save_job_settings()`. Jobs don't
handle the vault themselves: they mark their own fields `secret=True`, and declare the accounts they sign in
with:

```python
accounts = ((GOOGLE_ACCOUNT, "drive"),)  # the Google account, when the "drive" toggle is on ("" = always)
```

The job then gets a signed-in client from `ctx.services["google_drive"]` (absent while not connected).
Screens of their own (Extract Archive's) check `app.google.locked` and offer **Unlock** themselves.

### Good to know

* **Adding a new fingerprint to the phone erases the vault.** Android invalidates the key on purpose
  (otherwise a newly added finger could read it). TaskDeck notices, says so, and the job's setup check
  lists what to enter again. Keep the original key files (the Google `.json`, the Gemini key) somewhere
  safe, e.g. your password manager.
* **No screen lock on the phone, no vault**: Android refuses to create the key. The app says to set up a
  fingerprint or screen lock first.
* **Needs the APK built with the vault** (native plugins can't arrive as a live update). On an older APK,
  or on desktop, credentials stay in `state.json` as before, and the Settings tab says so.
* The in-app lock after 5 minutes is enforced by the app: within one app session Android keeps the
  storage key unlocked once released. Across app restarts it is enforced by the keystore itself.

## Plan: one copy on the AI Workstation (agreed 2026-12-08)

Today each device has its own copy: the phone's vault (or `state.json`) and TaskDeck Desktop's Credential
Manager. Setting a key up twice, and again whenever one device loses it, is the problem this solves.

**Stage 1 (done, phone; desktop to follow):** named, shared credentials and the guardrails above.

**Stage 2: a keys service on the workstation (service and phone done 2026-12-08; desktop to follow).**
* [taskdeck-keys/](../../taskdeck-keys/) on the workstation: `localhost:8102`, reached through Tailscale
  Serve on the workstation's name (`https://imustai.tailc54221.ts.net:8449`). It holds every credential by name, plus room for each
  job's plain settings (the phone doesn't sync those yet). Stored as they are in a `0600` SQLite file in a
  `0700` folder, like `~/.config/secrets.env`: not encrypted at rest (a key on the same disk wouldn't add
  much). The encrypted copy is stage 3's backup.
* Each device is **connected once**: `docker exec taskdeck-keys python -m keys_service pair` shows a code
  (good once, 10 minutes), entered in Settings → Credentials → Connect to the workstation. The device gets
  its own token (in its vault; the workstation keeps only a hash), revocable on its own
  (`... keys_service revoke <id>`).
* **Each device keeps its own copy** and works from it when the workstation is off. It syncs on start (after
  the unlock, with the fingerprint lock on), when a key is saved or removed, after 5 minutes away, and on
  Sync now (`core/keysync.py`):
  * a key the workstation has and this device doesn't is **restored** here;
  * one changed on the workstation, and not here since the last sync, is updated here;
  * one entered here is sent up; until then Settings lists it as **"Not on the workstation yet"**;
  * if both changed it, the workstation refuses (each change carries the revision it was based on), and
    Settings asks **"Keep this device's" or "Use the workstation's"**: neither is overwritten silently.
* **A key missing on a device is never sent up as a removal**: Android can erase the vault, and that must
  not erase the workstation's copy. Only Remove (the settings screen's explicit question) removes it there.
* If Android erases the vault, the device token goes with it: Settings says to connect again, and the next
  sync brings the keys back.

**Stage 3: an encrypted backup file, the manual way back in.**
* The workstation writes it whenever a key changes, with a copy in Google Drive, encrypted with a
  passphrase you choose. **Write the passphrase down**: it's the one thing to keep (no password manager).
* **Restore from backup** in both apps reads the file with the passphrase, for when the workstation is gone
  or a device can't reach it.

### For TaskDeck Desktop (stage 1 there)

The job host already sends each setting's `credential` name (`python/taskdeck_host.py`, `field_json`). To
match the phone, `src/shell.cpp` should:
1. store a secret setting that has a credential name under `TaskDeck/credential:<name>`, not
   `TaskDeck/settings:<job>:<field>` (`credentials::target`), so jobs sharing a key share one entry;
2. move existing `TaskDeck/settings:<job>:<field>` entries over the same way as the phone (all matching:
   one entry, then delete the old; differing: keep each and say so);
3. **never remove a key because its field is blank** (`Shell::save_settings` does today: with settings now
   kept as soon as a field is left, an emptied or not-yet-loaded field erases the key). Removing needs an
   explicit action that names the jobs sharing it.
4. Add a check like `tests/test_credentials.py` to `core_tests`.
5. Then stage 2: the same sync as `core/keysync.py` against the keys service (its API is at the top of
   `taskdeck-keys/keys_service/server.py`), with the device token in Credential Manager as
   `TaskDeck/settings:keys:token`. The rules to keep: restore what's missing, send up what changed here with
   its base revision, ask on a 409, never send a missing key as a removal.

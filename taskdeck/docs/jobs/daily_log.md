# Daily Log to Sheet

Paste the day's delivery log, tap **Parse log**, check the preview, tap **Save to sheet**. An AI model only
extracts values: the AI Workstation's llama.cpp first, and **Gemini as a fallback** when the workstation is
offline or fails. The phone itself writes the row to the sheet. All arithmetic happens in code
(`src/taskdeck/jobs/daily_log/record.py`). The full spec is in [daily_log_PRD.md](daily_log_PRD.md).

## One-time setup

### 1. Sheet headers
Row 1 must already contain these headers. The job never creates or fixes them, and it refuses to save if any
header is wrong:

| B | C | D | E | F | G | H | I | J | K | L | M | N | O |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| Departure Time | Departure Mileage | Online Time | Offline Time | Arrival Time | Arrival Mileage | Batch Count | Order Count | Earnings | Online Hours | Onclock Hours | **Gas At Mileage** | **Post-Gas Mileage** | **Miles Driven** |

When last checked, the sheet only had B–L. **Add M1, N1 and O1 before the first save.** A1 (the date column) is not checked.

After O: **P Active Hours**, **Q Session**, **R Gas Before Shift**, **S Gas After Shift** (R and S added
2026-12-21).

### 2. Google service account (current approach: key stored on the phone)
1. In Google Cloud Console, create a project (or use an existing one) and enable the **Google Sheets API**.
2. *IAM & Admin → Service accounts → Create*. No roles are needed.
3. Open the account → *Keys → Add key → JSON*. A `.json` file downloads.
4. Open the spreadsheet → **Share** → add the service account's `client_email` (in the JSON) as **Editor**.
5. Get the `.json` file onto the phone (e.g. Drive or a USB cable).

### 3. Job settings on the phone
Open the job, tap the **tune** icon (top right):

| Setting | Value |
|---|---|
| AI Workstation URL | the llama.cpp endpoint, e.g. `http://192.168.1.50:8080/v1/chat/completions` at home, or its Tailscale name/IP when away. `localhost` will **not** work from the phone. |
| AI Workstation model name | whatever llama.cpp expects (`local` is fine for a single-model server) |
| AI Workstation API key | the `--api-key` llama-server was started with (sent as `Authorization: Bearer …`); blank if none |
| Gemini API key (fallback) | create one at [aistudio.google.com](https://aistudio.google.com) → *Get API key*, then tap **Paste**. Pasting the whole curl example AI Studio shows also works; the key is pulled out of it. Leave blank for no fallback. |
| Gemini model(s) | `gemini-flash-latest` by default (resolved to `gemini-3.8-flash` on 2026-10-18); comma-separated list allowed. `gemini-flash-lite-latest` is always tried last. |
| Fallback URL | Gemini's OpenAI-compatible endpoint by default; any OpenAI-compatible chat API works |
| Sheet ID | pre-filled with the Instacart sheet |
| Tab name | `Database` (the tab of recorded values; a phone still set to `Sheet1` uses `Database`) |
| Google service account key | tap **Import file…** and pick the `.json`, or paste its contents |

llama.cpp must listen on the network, not just loopback: start it with `--host 0.0.0.0` (or the
Tailscale IP).

## Which model parses

1. The phone checks (3-second connect) whether the AI Workstation is reachable. If it is, the log goes there.
2. If the workstation is unreachable or returns an error, and a Gemini key is set, the log goes to Gemini.
3. The preview title says which one answered ("Row for 10/16/2026 · parsed by Gemini").
4. If both fail, the error names each failure, and the pasted text is kept.
5. If every model failed only because nothing could be reached (the phone lost its connection, for example
   switching between Wi-Fi and mobile data while the workstation was working), the status line says
   "No connection: waiting up to 5 minutes for it to come back…". Once a model can be reached again, all of
   them are tried once more from the start; if the connection isn't back in 5 minutes, the error says so.
   Cancel stops the wait. A model that answered with an error (a quota, a crash) means the phone was online,
   so there's no wait.

Gemini models are tried in order: the configured model(s), then always `gemini-flash-lite-latest`. **The free
tier has a per-model daily limit; on 2026-10-19 it was only 20 requests/day for `gemini-3.8-flash`**, so a second
model doubles the allowance. Flash-Lite parsed the PRD sample correctly in about 1 s.

* A model that isn't the last one tried gets one quick chance: a busy answer (HTTP 429 or 5xx, such as
  `gemini-flash-latest`'s 503 "high demand") moves straight to the next model, and it waits at most **15 s**
  for an answer. Gemini sometimes *hangs* for about 30 s before saying it's busy (seen 2026-12-05), and
  Flash-Lite answers in about 1 s, so waiting out the first model only delayed the parse.
* The **last** model waits up to 30 s and retries: a short `retryDelay` (≤ 20 s) is waited out once, busy
  errors (5xx) are retried after 2 s and 5 s, and a stall is retried once.
* A daily-quota error (HTTP 429 with a long `retryDelay`) fails that model at once, and the message says when
  it resets.
* **Settings → Test AI models** sends one tiny request to each configured model and shows the result and time
  (each test counts toward the daily limit).

Tested on 2026-10-18 against Gemini's free tier: the PRD §8 sample produces exactly the expected row, and a
log with two gas stops and a post-midnight arrival is correct. The first test showed Gemini reading
"Start time" as the online time when there was no "Online at" line, so the prompt now spells out which label
maps to which key.

On Gemini's **free tier**, Google may use what you send to improve its products. The log contains times,
earnings and mileage. Enabling billing on the AI Studio project (Google AI Pro includes monthly Cloud credit
that can cover this) makes it paid usage, which isn't used that way.

## Security note

The service-account key, the Gemini key and the AI Workstation key are kept in TaskDeck's **credentials
vault** (see [../CREDENTIALS.md](../CREDENTIALS.md)): Android's encrypted storage, whose key lives in the
phone's keystore and is only released after your fingerprint or phone PIN. They are not in `state.json`.
Still, the service-account key can edit any sheet shared with it: share only this one sheet with it, and
delete the downloaded `.json` from the phone after importing it.

The AI Workstation only parses; it never touches the sheet. The planned next step is **Google sign-in on the
phone (OAuth)**, which removes the service-account key. It goes in `jobs/daily_log/sheets.py` as another
`SheetBackend` (`rows()`, `write()`, `backup()`). The job, the preview and the header check don't change.

## One row per date, no gaps

* **Saving** reads the tab first and writes the new row directly under the last filled row (never
  Google's "append", which guesses where the table is and put a row above the headers when A1 was blank).
  * Date already in the sheet with the same values: nothing is written ("Already in the sheet").
  * Date already there with different values: the differences are listed and a **Replace row N** button
    overwrites that row. Nothing is replaced without that tap.
  * Date there more than once: the save is refused until the sheet is reconciled.
  * A split day is matched by date and session. Its session 1 replaces a one-row day (after the tap), and a
    one-row save of a day that's already split is refused.
  * Active Hours (column P) comes from the log's "6 batches for 8 hours and 24 minutes" line, written as
    8:24. A log without that line leaves the cell as it is, so a value typed in by hand stays.
* **Reconcile Daily Log sheet** (a second job, using the same settings) checks the tab and previews the fixes:
  removes blank rows, keeps one row per date (per session on a split day; identical copies: the first; differing copies: the most
  complete, listing what differs), rewrites dates typed as text in another form (e.g. 2026-10-18) as M/D/YYYY, and sorts by date. Rows without a readable
  date are kept at the end and pointed out.
* **Empty cells**: "-" means the value is known to be missing, which is fine. An empty calculated column
  (Online Hours, Onclock Hours, Miles Driven) gets "-" when one of its inputs is "-", or its calculated
  value when all inputs are there (same formulas as parsing; `record.DERIVED`). An empty calculated column
  whose input is empty isn't reported, but the empty input is: every other empty cell (except the gas
  columns, where empty means no gas stop) is listed under "check by hand" as one compact line per row (`Row 2 (9/3) Missing: Dep time, Dep mi, ...`, at most two phone lines; short names from `Column.short`). **Apply fixes** first copies the
  tab to a `Backup <date time>` tab, refuses if the sheet changed since the preview, then rewrites rows 2
  onward. Formulas are kept.
* Opening **Daily Log to Sheet** shows a "needs tidying" heads-up with a button to the reconcile job when
  the sheet has any of these problems.

## How it maps to the PRD

| PRD | Where |
|---|---|
| `parse(text)`: no side effects | the job's pipeline: require → model configured → ask AI model → calculate → preview |
| `commit(record)`: the only side effect | `DailyLog.commit` → `sheets.save_record` (header check, one row per date, write below the last filled row) |
| Column map: the only source of layout truth | `record.COLUMNS` (header, record field, preview label, optional flag) |
| Stale preview can't be saved / no double save | the host's job screen: editing any input discards the preview; the Save button is disabled while saving and after success |
| Adding a note type | prompt key in `extract.py`, calculation in `record.build_record`, one `Column` in `record.COLUMNS` |
| Acceptance tests | `tests/test_daily_log.py` (§8 example, no gas, two gas stops, midnight, missing fields, headers missing/swapped, model errors) |

## Two tabs: Database and Estimated

* **Database** holds only what was actually recorded, plus columns calculated from recorded values.
  Daily Log to Sheet writes here, and nothing estimated is ever written here.
* **Estimated** is for reading and charts. **Reconcile Daily Log sheet** rebuilds it from the Database
  every time you tap **Update sheet**, after any fixes to the Database. Edit the Database, never this tab:
  it's overwritten.
  * Estimated cells are in grey italics, and the last column lists what was estimated that day.
  * A time comes from its partner time and the typical gap between them, measured from the Database's
    recorded days (the median, needing at least 5 days): Online = Departure + gap, Arrival = Offline + gap,
    and back. On 2026-12-05: Departure → Online 19 min, Offline → Arrival 25 min.
  * A recorded Online or Onclock Hours value fixes a missing end exactly, so it's used before the typical gap.
  * Hours and Miles Driven are then calculated from the filled-in values. Miles Driven with no mileage
    readings comes from on-clock hours × typical miles per on-clock hour (15.8 on 2026-12-05).
  * A gas stop the log missed (the range went up during the day, and the gas columns are `-`): the
    post-gas range is the typical one (581 on 2026-12-06), and the range at the stop is whatever makes the
    day's miles typical for its on-clock hours, but never more than the departure range. 11/4/2026
    (92 → 470 in 6 h) became: gas at 92, filled to 581, 111 miles.
  * Never estimated: mileage readings, batch and order counts, earnings, gas, Active Hours, and days off.
  * The gap is a median, so the odd unusual day barely moves it. A gap over 3 hours, or a Miles Driven
    below 0 or over 500, is treated as a typo and left out.
* **Active Hours** (column P) is copied across to the Estimated tab as it is. It's meant to be Instacart's time on batches;
  the reconcile check points out rows where it equals Online Hours, which means it was copied from there.
  Reconcile also points out impossible mileage: a reading over 999 (speech-to-text has written "four
  hundred two" as 4002 three times), a negative or huge Miles Driven, and a range that went up with no gas
  stop recorded. Parsing warns about the first and the last before you save, and leaves Miles driven empty
  rather than negative.

## Sanity checks

Each parsed log is checked before you save it, so a misheard number can be fixed while the log is still
there. They only warn: **Save anyway** saves.

* **In the preview:** the weekday in the log's first line against the date; times in order (a time after
  midnight counts as the next morning); leaving to going online (5–45 min); miles per online hour, or per
  on-the-clock hour when online hours aren't known (10–30); Active Hours not more than online hours; orders
  not fewer than batches; earnings per order ($7–$25); fill-ups where the range goes up, ends no higher than
  a full tank (620), and starts below 120. With **Car's average mpg** set (37.4 on 2026-12-21), a gas line
  with an amount is checked against the range it added (about $2.50–$6 a gallon). Several days pasted
  together, and a split day's sessions, are also checked against each other.
* **At Save:** the same, against the sheet: the limits are learned from its rows once 15 days have a value
  (a 99% prediction interval on the log scale: where 99% of normal days fall), and the day is checked against the day before and after.
  The range can't go up from one shift's end to the next shift's start without gas bought in between, nor
  drop by more than 100 a day between shifts (errands and the gym; the learned limit only widens this). A
  date in between with no row at all skips this check. Save asks only about what the preview didn't show.
* **In Reconcile:** all of it, over the whole sheet, listed under "Check by hand".

On 2026-12-21 the checks found, in the sheet: fill-ups at 149 (9/12) and 144 (9/25); 9/13 session 1 at
33 miles an hour; 10/31 online 38 minutes after leaving; and five times the range went up between shifts
with no gas logged (9/15 → 9/18, 9/20 → 9/22, 9/26 → 10/3, 10/4 → 10/6, 12/6 → 12/7).

### Gas bought outside a shift

Log it in that day's log, or the next working day's for a fill-up on a day off:

* `Gas before shift at 44, filled to 142, $11.03`: since the last shift ended, before this one.
* `Gas after shift at 30, filled to 590`: after getting home.

The amount is optional. It goes in **Gas Before Shift** (column R) or **Gas After Shift** (S) as
`44 → 142`; several are separated by commas. It doesn't count toward Miles Driven (that's only the
shift's own driving), but it explains the range going up between days. `-` in R or S means gas was bought
but the readings aren't known, which stops the warning. A save leaves R and S as they are when the log
doesn't have them, so they can be typed in by hand. On a split day, gas before goes on the first session's
row and gas after on the last.

## Open questions (from the PRD, still open)

- Gas math beyond miles driven (gallons, cost)? The car's mpg is now a setting, used only to check a
  gas line's amount.
- Will Batch Count be written into the log, or stay blank?

## Several days at once, and days off

* **Several days in one paste:** put a blank line (Enter twice) between them. A blank line only starts a
  new day when the next line begins with a date, so a blank line inside one day's log doesn't split it. Each
  day gets its own preview; **Save to sheet** saves them in order. If one needs your OK (its date already has
  a row with other values), it stops there, says what it already saved, and the button replaces that row and
  saves the rest.
* **A day off:** just the date and `Off` (e.g. `12/3 Off`). That's decided without a model: the date, and
  `-` in every other column.
* **A split day** (went offline, then back online later): log `Offline at` / `Offline mileage`, then
  `Back online at` / `Back online mileage`, and carry on as usual. It's saved as one row per session, numbered
  in the **Session** column (Q); a normal day leaves it empty. What happened during the break doesn't count:
  session 1 ends at its offline time and range (Arrival Time `-`), and session 2 starts at its back-online
  time and range (Departure Time `-`). Onclock Hours and Miles Driven cover each session's own span.
  Instacart reports batches, orders, earnings and active hours for the whole day, so they go on the last session's row,
  with `-` on the others. The Estimated tab never fills in the `-` at a break, and the Report counts a split
  day as one day.
* After a successful save the log is cleared, ready for the next one.

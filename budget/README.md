# Budget drop folder

Upload a Bank of America CSV export from any device at home (or drop it into a folder); its transactions land in a SQLite file, categorized by
`rules.txt`, which you edit by hand. Python 3.10+, standard library only: nothing to install.

Plan and next steps: [PLAN.md](PLAN.md).

## Run it

```bash
python budget/budget.py watch          # watch the drop folder; Ctrl+C to stop
python budget/web.py                   # or: the upload page on port 8092, plus the watcher
```

On Bank of America's site: account → **Download transactions** → **Microsoft Excel format** (it's a `.csv`).
Then upload it with TaskDeck's **Upload bank exports** job (below), or open the upload page on your phone or any
computer (the address is set up below), pick the account and drop the file, or save it straight into the drop folder. The new rows are stored right away (within a few seconds for the drop
folder), the CSV is kept under `archive/<account>/`, and everything is categorized.

The page has no login, so keep it on the home network or Tailscale; don't forward the port to the internet.

```bash
python budget/budget.py summary            # totals per category for the latest month
python budget/budget.py summary 2026-03    # a specific month
```

The summary covers all accounts together, so transfers between your own accounts net to zero.

Default locations (all under `~/budget/` unless `BUDGET_HOME` is set):

| What | Where | Override |
|---|---|---|
| Drop folder | `~/budget/drop/` | `--folder` or `BUDGET_DROP` |
| Store | `~/budget/budget.db` (tables `transactions`, `imports`, `categories`) | `--db` or `BUDGET_DB` |
| Every uploaded file | `~/budget/archive/<account>/` (next to the store) | |
| Backups made by undo/rebuild | `~/budget/backups/` (newest 10) | |
| Rules | `budget/rules.txt` in this repo | `--rules` or `BUDGET_RULES` |
| Receipts | `budget/receipts.tsv`, next to the rules | `--receipts` or `BUDGET_RECEIPTS` |
| Stores | `budget/stores.tsv`, next to the rules | `--stores` or `BUDGET_STORES` |
| Suggestions | `budget/rules_suggested.txt`; in Docker, `~/budget/rules_suggested.txt` | `--suggestions` or `BUDGET_SUGGESTIONS` |

**Accounts.** A file directly in `drop/` is `checking`; `drop/bills/` and `drop/savings/` are those accounts.
(The upload page does this for you.)

**Overlapping exports are fine.** Download "this year so far" every time if you like: a transaction already in
the store is skipped (matched on account, date, description, amount and running balance, so two identical
purchases on the same day still both count).

A file the script can't read goes to `drop/failed/` with the reason printed.

## Mistakes: checks, undo, rebuild

Before storing a file, two checks run. A failed check stores nothing; the page says why and asks whether to
store it anyway, and a drop-folder file goes to `drop/failed/`.

- **File name:** the page asks first if the name says another account (`daily`/`chk` = checking, `bill` = bills,
  `sav` = savings).
- **Running balance:** the file is refused if its transactions are already stored under another account, or if
  it doesn't carry on from the account's stored balance. That second case also fires when days are missing
  between two downloads; store it anyway if that's what happened.

Every upload is numbered and its file is kept, so the store can always be rebuilt from the files:

```bash
python budget/budget.py imports           # every upload: number, time, account, rows, new
python budget/budget.py undo              # take back the latest upload (or: undo 7)
python budget/budget.py redo 7            # put an undone upload back
python budget/budget.py rebuild --upto 6  # keep uploads up to #6 (the last good one); later ones are undone
python budget/budget.py rebuild           # rebuild from every upload that isn't undone
```

Undo and rebuild replay the remaining files in order, so rows another upload also contained stay. Each one saves
the previous store in `backups/` first. To force a file in from the command line:
`budget.py ingest --force --account savings FILE`.

## Categories

`rules.txt` lines look like `SUNOCO = Motor Fuel`: if the pattern appears anywhere in the description (any case),
the transaction gets that category. The first matching line wins, so put specific patterns above general ones.
`[bills] PATTERN = Category` only applies to that account, and `PATTERN $52.31 = Category` only to that amount (a
yearly fee whose bank text is the same as the monthly one's). Categories for budget lines are named exactly like the
Expense column of the budget sheet's SnapShot tab: that's how the TaskDeck budget jobs match them
([taskdeck/docs/jobs/budget.md](../taskdeck/docs/jobs/budget.md)). After editing:

```bash
python budget/budget.py categorize     # re-applies rules.txt to every stored row
```

Transactions no rule matches are grouped by merchant and written to `rules_suggested.txt`, one suggested line
each. They are **never applied automatically**: copy the lines you agree with into `rules.txt` (fix the category
or shorten the pattern first if needed) and run `categorize`.

### Which store a transaction is

`stores.tsv` turns the many ways a store is written into one name: `WAL-MART #3608`, `WM SUPERCENTER` and a
receipt's `Walmart Supercenter` are all **Walmart**. Tab-separated, header `pattern	store`, tried in order,
first match wins. Both sides are compared as a *key*: uppercased, letters and digits only (`Giant-Eagle #1` is
`GIANTEAGLE1`), and a pattern matches when its key is anywhere in the text's key. A pattern needs at least 3
letters or digits; put a more specific one before a shorter one it contains.

`categorize` (and every upload) sets `transactions.store` from it (NULL when nothing matches; the feed has it
as `store`), and writes the list into the `stores` table, replacing it whole, for photo-ocr to apply the same
patterns to the store names on receipts:

```
stores (position INTEGER PRIMARY KEY, pattern TEXT, key TEXT, store TEXT)   -- first position first
```

### Which categories come with a receipt

`receipts.tsv` says, for each category, whether its transactions ever come with a receipt: `expected`
(groceries, gas, dining out) or `never` (subscriptions, bills, fees, transfers, income). Tab-separated, header
`category	receipt`. `categorize` (and every upload) writes it into the store's `categories` table, replacing it
whole:

```
categories (name TEXT PRIMARY KEY, receipt TEXT NOT NULL CHECK (receipt IN ('expected', 'never')))
```

Other projects read that table: photo-ocr leaves `never` charges out of "charges without a receipt". A category
not in it counts as `expected`. When `rules.txt` gets a new category, add it here too: `categorize` names any
it can't find.

### Let the local model suggest categories

Without a model, suggestions read `MERCHANT = ?`. Point it at llama.cpp's `llama-server` (OpenAI-style
`/v1/chat/completions`) and it fills in a category. Each merchant is asked about once, and it's offered your
existing categories so it reuses them.

| Variable | Value |
|---|---|
| `LLM_URL` | llama-server's address, root or full `/v1/chat/completions` URL, e.g. `http://localhost:11435` |
| `LLM_API_KEY` | the `--api-key` llama-server was started with (sent as `Authorization: Bearer ...`) |
| `LLM_MODEL` | optional model name |

`BUDGET_LLM_URL` / `BUDGET_LLM_KEY` / `BUDGET_LLM_MODEL` override these for this project only.

Keep the key out of the repo and out of chat: put it in `~/.config/secrets.env` (below).

## Run it on the AI Workstation (Docker)

It has the battery backup and runs llama.cpp, so the key never leaves that machine. The page and the watcher run
in one container; your data stays in `~/budget` on the workstation, outside the container.

1. Clone the repo, and create the data folder and the secrets file (readable only by you):

   ```bash
   git clone https://github.com/jbalcomb/ScratchPatch.git ~/develai/ScratchPatch
   mkdir -p ~/budget ~/.config && touch ~/.config/secrets.env && chmod 600 ~/.config/secrets.env
   nano ~/.config/secrets.env
   ```

   ```
   LLM_URL=http://localhost:11435
   LLM_API_KEY=your-llama-server-key
   LLM_MODEL=your-model-name
   ```

   Other projects on this machine can read the same file. Write it as plain `KEY=value`: no spaces around `=`
   and no quotes (Docker keeps them as part of the value; watch for curly quotes pasted from a phone or doc).
2. Start it. It restarts on its own after a crash or reboot:

   ```bash
   cd ~/develai/ScratchPatch/budget
   docker compose up -d --build
   docker compose logs -f              # watch it work; Ctrl+C stops watching, not the service
   ```

   If `id -u` isn't `1000`, start it with `UID=$(id -u) GID=$(id -g) docker compose up -d --build` so the files
   it writes in `~/budget` stay yours.
3. Give it an HTTPS address through Tailscale, so only your own devices can reach it. It's set up as the
   **Tailscale Service** `budget`, forwarding to `localhost:8092`:

   **https://budget.tailc54221.ts.net**

   The TaskDeck budget jobs use that address by default. The simpler alternative is Tailscale Serve on the
   workstation's own name:

   ```bash
   sudo tailscale serve status         # see whether something already uses https:443
   sudo tailscale serve --bg 8092      # or, if 443 is taken: sudo tailscale serve --bg --https=8443 8092
   ```

   It prints the address, like `https://ai-workstation.tail1234.ts.net`. The very first visit can fail with
   `ERR_SSL_PROTOCOL_ERROR` for up to a minute while Tailscale fetches the certificate; reload. If it says HTTPS isn't enabled, turn on
   MagicDNS and HTTPS Certificates in the Tailscale admin console (DNS page) and run it again. The setting
   survives reboots. On the phone, open that address and use Chrome's menu, "Add to Home screen".

The page only listens on the workstation's own `localhost:8092`; Tailscale is the way in, so there is no
firewall port to open.

**After pulling new code:** `git pull && docker compose up -d --build`. Rules edits need no rebuild.

### Upload from TaskDeck

`POST /api/upload` takes a batch of exports as JSON (`{"files": [{"name", "data" (base64), "account" or null}],
"force", "dry_run"}`), from TaskDeck's **Upload bank exports** job:

* **The account is worked out** when not given: the one whose stored running balance the file carries on from
  (or shares transactions with). The file name (`daily`, `bill`, `sav`) only decides between accounts that both
  fit. A file that fits none, or two with no name to tell them apart, is refused with the reason.
* **All or nothing:** if any file is refused, none is stored. Two files for one account are refused too.
* **Empty exports** (Bank of America's line of text when there were no transactions) are acknowledged and store
  nothing; the upload page accepts them the same way.
* **`matches.log`** next to the store gets a JSON line per file, every time (dry runs too): its name, size and
  SHA-256, the account picked, what the file name says, the accounts its balance fits, the account chosen and the
  outcome (and an empty export's text). It's there to see later where matching went wrong.

### Feed for the TaskDeck budget jobs

`GET /api/transactions?since=YYYY-MM-DD` (same address as the upload page) returns each account's latest
balance and the transactions from that day on, as JSON. Read-only; the phone reaches it through Tailscale.

`GET /api/categorize?d=GIANT%20EAGLE&d=...` returns `{"categories": ["Groceries", ...], "stores": ["Giant Eagle", ...]}`:
what rules.txt and stores.tsv give each description (`account`, default `cash`, for `[bills]`-style rules; null when no rule matches). Update budget uses
it for the Line of the cash receipts it adds to the Cash tab. Read-only.

`POST /api/pending` stores the bank's pending ("Processing") rows, as Flow Maker reads them off each account's
activity page. JSON body:
`{"accounts": [{"account": "checking", "captured_at": "2026-12-29T05:10:00-05:00", "balance": 8000,
"rows": [{"description": "PURCHASE 12/28 WM SUPERCENTER #2359 ASHTABULA OH", "amount": -969, "balance": 8000}]}]}`.
Amounts and balances are in cents. `balance` is the page's current balance; leave it out (null) to use the first
row's. A row's `date` (YYYY-MM-DD) is optional: without it, the MM/DD in its description is used, else the
capture's day. Each account given is replaced whole, `rows: []` included (nothing pending); an account left out
stays as it was. A bad account or row is a 400 and stores nothing. The rows get their category and store like
transactions, and come in the feed as `pending` (with `pending_captured`: when, how many, the balance). They're
never added to the transactions: the export brings each one once it posts.

### Commands by hand

```bash
cd ~/develai/ScratchPatch/budget
docker compose exec budget python budget.py summary
docker compose exec budget python budget.py categorize     # after editing rules.txt
docker compose exec budget python budget.py imports        # then undo / redo / rebuild, see "Mistakes"
```

### From the phone

The upload page is the everyday path. For the commands above, use Tailscale SSH: run `sudo tailscale set --ssh`
once on the workstation, then connect from an SSH app on the phone (Termius or JuiceSSH) to `100.83.88.59` with
your Linux username. No keys or passwords to manage.

## Tests

```bash
python -m pytest budget/tests
```

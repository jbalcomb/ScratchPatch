# Photo OCR

Phone photos read by local models on the AI Workstation and turned into checked, structured records. Two kinds
of photo go through the same pipeline:

- **Receipts:** store, date, tax, total and line items.
- **Products:** name, brand and size from the packaging.

Two things are built on those records:

- **Shopping list:** receipt lines are matched to products, which gives purchase history, prices and where
  you buy things, and from that what is due again.
- **Bank reconciliation:** receipts are matched to the bank transactions in the budget project's store.

The design is in [PRD.md](PRD.md); the HTTP API is in [API.md](API.md).

## How it fits together

```
photos (capture page, Immich albums, Syncthing, Google Photos Picker)
  -> Immich, and one row per photo in the store
  -> read by each configured engine (engines.json, through the workstation's llama.cpp router)
  -> checks + engine agreement -> auto-accepted, or the review queue (or "retake")
  -> receipts and products
       -> receipt lines matched to products -> purchase history -> shopping list
       -> receipts matched to bank charges read from budget.db
```

| Part | Where |
|---|---|
| Reading photos: prompts and schemas per kind, model and OCR calls | `parsing.py` |
| Checks, engine disagreement, confidence and buckets, per kind | `checks.py` |
| The pipeline: ingest, batches per engine, review, corrections | `service.py` |
| Store: SQLite, the PRD's tables plus corrections, stores, bank copy | `db.py` |
| Immich client (or a local folder without Immich) | `immich.py` |
| Google Photos Picker | `picker.py` |
| Catalog matching, purchase history, shopping list | `catalog.py` |
| Bank reconciliation against budget | `reconcile.py` |
| HTTP API, phone pages, background worker | `web.py`, `pages.py` |
| Bake-off: compare engines on labeled receipts and products | `bakeoff.py` |

The TaskDeck jobs are in `taskdeck/src/taskdeck/jobs/photo_ocr/`
([taskdeck/docs/jobs/photo_ocr.md](../taskdeck/docs/jobs/photo_ocr.md)). The screens that need the photo
beside the editable fields are web pages served by the service; the TaskDeck jobs list what needs doing and
link to them.

## Status

Built: everything above. Not yet run against the real Immich, Google, or on real photos; the tests use
stand-ins for those (see **Not yet tried for real** at the end). The models are on the workstation and load
(`qwen3-vl-8b`, `paddleocr-vl`).

**Until the bake-off picks engines,** both kinds use the first engine in `engines.json`.
`PHOTO_OCR_RECEIPT_ENGINE` and `PHOTO_OCR_PRODUCT_ENGINE` choose; two names, comma-separated, run both and
send readings they disagree on to review.

## The service

One process: the API, the phone pages and a background worker. The worker checks Immich every minute (and
right away after an upload), reads pending receipts and products engine by engine (so the model server loads
each model once per batch), and matches receipt lines to the catalog. Python 3.10+, standard library;
Pillow recommended.

```bash
python web.py                      # http://127.0.0.1:8093, data in ~/photo-ocr (PHOTO_OCR_HOME)
python web.py work                 # one round of background work, printed (handy over SSH)
python web.py export-labels        # approved receipts and products -> the bake-off set
```

### On the workstation (Docker)

1. **Settings** (optional to start). Put any of these in `~/.config/photo-ocr.env`; the model server and key
   come from `~/.config/secrets.env` (`LLM_URL`, `LLM_API_KEY`), like budget:

   | Variable | What |
   |---|---|
   | `IMMICH_URL`, `IMMICH_API_KEY` | Immich, e.g. `http://localhost:2283`. The key needs asset upload/read and album read/create/update. Without them, photos stay in `~/photo-ocr/photos/`. |
   | `PHOTO_OCR_RECEIPT_ENGINE` | engine(s) from `engines.json` for receipts, e.g. `qwen3-vl-8b` or `qwen3-vl-8b,tesseract+llm` |
   | `PHOTO_OCR_PRODUCT_ENGINE` | engine(s) for product photos (default: the receipt engines) |
   | `PHOTO_OCR_LLM_URL`, `PHOTO_OCR_TEXT_MODEL` | model server and text model for the OCR engines' text step and hard catalog matches (default `LLM_URL` and `qwen3-vl-8b`, so this work doesn't load the coding model) |
   | `PHOTO_OCR_RECEIPTS_ALBUM`, `PHOTO_OCR_PRODUCTS_ALBUM` | Immich album names (default `Receipts`, `Products`; created if missing) |
   | `IMMICH_LIBRARY_ID` | the Syncthing external library (below) |
   | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `PHOTO_OCR_PUBLIC_URL` | Google Photos Picker (below) |

2. **Start it:**

   ```bash
   mkdir -p ~/photo-ocr && cd ~/develai/ScratchPatch/photo-ocr && docker compose up -d --build photo-ocr
   ```

   Logs: `docker logs -f photo-ocr`. Check: `curl -s http://127.0.0.1:8093/api/health`.

3. **Reach it from the phone** with Tailscale Serve, HTTPS and your own devices only:

   ```bash
   sudo tailscale serve status                      # see what already uses which port
   sudo tailscale serve --bg --https=8444 8093      # budget already has 443
   ```

   The address is like `https://<workstation>.<tailnet>.ts.net:8444`. Open `/capture` on the phone and use
   the browser's *Add to Home screen* to install it like an app. Put the same address in the TaskDeck Photo
   OCR jobs' settings.

**After pulling new code:** `git pull && docker compose up -d --build photo-ocr`.

### Getting photos in

- **Capture page** (`/capture`): choose *Receipt* or *Product*, take one or more photos (*Add another photo*
  between shots of a long receipt, or of a product's front and back), then *Done*. All photos before *Done*
  are one receipt or one product.
- **Immich albums:** a photo added to the *Receipts* album in the Immich app becomes a receipt, and one added
  to *Products* becomes a product (one photo each; *Merge into* on the receipt page joins a receipt
  photographed in parts, and on the product page joins two photos of one product).
- **Syncthing:** sync a phone folder to the workstation, with `Receipts/` and `Products/` subfolders. In
  Immich, add the synced folder as an external library (Administration → External libraries) and set
  `IMMICH_LIBRARY_ID` to its id (it's in the library page's URL). The service adds new photos from those
  subfolders to the matching album.
- **Google Photos Picker** (`/picker`): pick photos in Google Photos; they're copied into Immich.
  One-time setup in the Google Cloud console:
  1. Create a project, enable the **Google Photos Picker API**.
  2. OAuth consent screen: External, add yourself as a test user.
  3. Credentials → OAuth client ID → **Web application**, with authorized redirect URI
     `https://<your Tailscale Serve address>/picker/callback`. Set `PHOTO_OCR_PUBLIC_URL` to that address
     (without `/picker/callback`) and the client id and secret in `photo-ocr.env`.
  4. Open `/picker` and sign in. While the consent screen is in *Testing*, Google expires the sign-in
     after 7 days; sign in again then.

### Checks and review

Every reading, receipt or product, lands in one of three buckets:

| Bucket | Receipt | Product |
|---|---|---|
| **auto** (saved without review) | items + tax = total, discount lines = the savings printed (if any), plausible date, known store, prices look like prices, engines agree | the name says what it is, the size has an amount and a unit, engines agree |
| **review** | a check failed (including a store seen for the first time) or the engines disagree | a check failed or the engines disagree on name, brand or size |
| **retake** | total or date unreadable (a date that reads two ways goes to review) | no name readable |

`/review` shows receipts that need a look and, under *Products to check*, products. Suspect fields are
highlighted and each engine's reading is shown where they differ. *Approve* saves the edits, keeps every
change as a correction (so `export-labels` grows the bake-off set) and moves to the next one. *Read again*
re-reads with the current engines. It sends the same prompt and photos as before, and the model answers the same way
(temperature 0), so it changes a reading only after something changed: a new prompt version, a photo turned
or added.

When items + tax don't equal the total and leaving out one line would fix it, the sum check offers a
*Remove* button for that line (one per line when two would each do it); when it is short by exactly the price of
a line it read, *Add another* (that line may be printed twice and read once). That case is also said at the top of the
page and in the sum check's detail (so TaskDeck's result shows it). It only offers; you decide.
*Save* and *Approve* run the checks again on the receipt as edited, and the sum check follows your edits live.

**Dates** are converted in code from the date as printed, never by the model. One that reads one way
(2026-11-04, Nov 4 2026, 25/10/26) is used as is. One that reads two ways (11/04/26) uses the store's learned
order (month or day first); a store with none yet sends the receipt to review with a button per reading, and
approving it teaches the store.

### The same receipt scanned again

A receipt read with the same store (however its name was read), date and total as one already stored is not
saved by itself: it goes to review with a *duplicate* check, and its page says "Possibly the same receipt as
#83" with *Delete this one* (approve it instead if it is another purchase). *Possible duplicates* in the Review
list shows every group of receipts sharing a store, date and total, including ones from before this check. When a
duplicate is already matched to the bank charge, delete the later copy: the next *Match* gives the charge to the
one kept.

### Lines a store prints that aren't items

Some stores print lines with an amount that aren't items (Meijer's SPECIALS and MEIJER SAVINGS, a department
heading such as GROCERY). When you take such a line out of a receipt and approve it, the store learns it: later
receipts from that store (however its name was read) have it taken out in code before the checks, and the review
page lists what was taken out, each with *Put back* (which also stops the store taking it out). A text you approve
as an item at a store is never taken out there. The model's reading is kept as it came, so the error log still
counts these lines as its mistakes ("store's non-item line"), and the bake-off still shows whether a prompt stops
making them. Receipts approved before this was kept teach their stores from the error log, once. The prompt
itself names no store: what is particular to a store lives in code.

### Reading errors

To tune the model you have to measure it, so every receipt you approve by hand is compared with what the model
read: every reading of it (an earlier one before *Read again*, a second engine's), each under its engine and
prompt version. Each difference gets a category by a fixed rule (`errors.py`), and what no rule explains is
counted as an extra line, a missed line, or a misread field, never guessed:

| Category | Rule |
|---|---|
| summary line read as an item | a line not on the receipt whose amount is the other lines' total (subtotal) or the discount lines' total (savings), or whose text says subtotal, total, savings, saved or balance |
| store's non-item line read as an item | a line not on the receipt that its store prints and review taught us isn't an item (below) |
| line listed twice | a line not on the receipt with the same text and price as another (photo overlap) |
| line printed twice, read once | a line on the receipt twice (bought twice) that the reading has once |
| line not on the receipt / line left out | any other line added, or missing |
| price misread / line text misread | the same text with another price, or the same price with other text |
| total, tax, date misread | the field differs; the date approved isn't any reading of what the model says is printed |
| date order | the model read the date right but the store's learned order picked the other reading (code, not model) |

Errors come from the model's own reading, before anything is fixed, so fixes can't flatter the numbers. Lines
removed with the sum check's button are marked as found by it. Receipts approved automatically aren't counted:
nobody checked them. Receipts approved before this was added are compared by the worker once.

`/stats` shows the errors by prompt version, engine and store (readings, how many had errors, each category)
and the latest ones with links; JSON at `/api/errors`. The log is `reading_reviews` and `reading_errors`.

### Photos: duplicates, turning, tags, barcodes

- **The same photo twice** is refused before it is uploaded: each photo's checksum covers its picture only, not
  its metadata, so a copy re-tagged by a gallery "rotate" or with its date fixed is still the same photo. TaskDeck
  asks first (`POST /api/photos/known`) and uploads nothing already sent, saying where it went. Photos stored
  before this get their checksum from the worker.
- **Turn ↻** under each receipt and product photo, for one the phone saved sideways (the orientation tag is often
  wrong when shooting at odd angles). It is kept with the photo, which itself never changes; the next *Read
  again* reads it upright.
- **Add a photo** on a product page: its tag, its label, its back; the product is read again with every photo.
  The product prompt reads packaging, labels and tags, and says the product's kind: packaged goods need a size
  with an amount and unit, clothing takes the size on the tag (L, 34W 32L), anything else may have none.
- **Main photo**: *Make main photo* on a product page picks the one the gallery and TaskDeck's *Find product*
  show; the tag and label photos stay with it (every *Read again* reads them all).
- **UPC / EAN**: decoded from the barcode in a photo (zbar, in the Docker image), else the digits the model read
  under it, and kept only when the check digit is right. A second product with the same barcode goes to review
  as probably the same product (merge it on its page). Later: matching receipt lines that print UPCs.

### Handwritten notes and cork boards

The third kind of photo (NOTES-PRD.md). Phase 1: TaskDeck sends a note's pages (or a board's photos) to
`POST /api/notes`; the originals go into Postgres, full size; the worker reads them with the vision model into
Markdown that keeps the layout (→ arrows, `[box]` groups, **emphasis**, ~~crossed out~~) and marks what it
couldn't read as `[word?]`; `/notes` lists them and `/notes/<id>` shows the photo beside the transcript to fix
and approve. *Turn ↻* sets a photo upright (kept; the next reading gets it upright). Approving measures every
reading of the note against the approved transcript: words and characters wrong, and how many `[?]` marks
were right anyway; `/stats` shows it by prompt version and engine. Filing into Obsidian and Neo4j is phase 4.

Notes live in voice-rec's Postgres server, in a database of their own. Once, on the workstation (it reads
voice-rec's database password and port from `voice-rec/.env`):

```bash
cd ~/develai/ScratchPatch/voice-rec && P=$(grep '^VOICE_REC_DB_PASSWORD=' .env | cut -d= -f2-) && PORT=$(grep '^VOICE_REC_DB_PORT=' .env | cut -d= -f2-) && docker exec voice-rec-db createdb -U voicerec notes && echo "NOTES_DATABASE_URL=postgresql://voicerec:$P@127.0.0.1:${PORT:-5433}/notes" >> ~/.config/photo-ocr.env
```

Then rebuild photo-ocr (`docker compose up -d --build photo-ocr`). The tables are made on start;
`/api/health` says `"notes": "ok"` (or why the database doesn't answer; `null` when `NOTES_DATABASE_URL` isn't
set). `PHOTO_OCR_NOTE_ENGINE` picks the vision engine (default: the receipt engine). Back up with voice-rec's
`pg_dump` line, with `notes` for the database name.

### Catalog, shopping, reconciliation

- **`/items`:** receipt lines with no product yet, with a suggestion (text similarity, or the text model for
  abbreviations). Confirming saves an alias, so the same receipt text matches by itself next time.
  *Not a product* is for bag fees and the like. Products waiting for review can already be matched.
- **`/products`:** the gallery; each product page has its readings, checks, aliases and purchase history.
- **`/shopping`:** products due again. The rule is a placeholder until the PRD's open question is settled:
  due when the days since the last purchase reach 90% of the usual days between purchases (two or more
  purchases needed).
- **`/reconcile`:** *Match* reads the latest bank transactions from the budget store (`~/budget/budget.db`,
  read-only; bank exports are imported in budget, and more accounts are added there), then matches each
  approved receipt to a charge with the same amount, a similar merchant, and a bank date from one day before
  to five days after the purchase. The bank date is the purchase date the description prints ("MEIJER STORE
  #309 12/11 PURCHASE"), else the day it posted. Receipts are matched in date order, the earliest taking the
  earliest charge that fits (of the best-fitting store), so two purchases of the same amount a few days apart
  pair the right way round. Stores come from budget: it names each charge's store (`transactions.store`, from
  `budget/stores.tsv`) and photo-ocr applies the same list (budget's `stores` table) to each receipt's store
  name, so "WM SUPERCENTER", "WAL-MART #3608" and a receipt's "Walmart Supercenter" are all Walmart. When both
  have a store, the same store matches and a different one rules the charge out; otherwise the name similarity
  decides. Matching a receipt by hand whose store name isn't in the list shows the `stores.tsv` line that would
  cover it, to add in budget (photo-ocr never writes budget's files). Automatic matches are worked out afresh on every run (a charge freed by deleting a
  duplicate receipt goes to the other copy); matches made by hand stay. Charges whose budget category never comes with a receipt (budget's
  `categories` table, `receipt = 'never'`: Spotify, car insurance, transfers, …) are never matched and not
  listed; a category budget doesn't list, or none, still expects a receipt.
  *No receipt* on a charge marks that charge only (a cash withdrawal, an online order): it leaves the list and is
  never matched, with *Undo* under "Marked as no receipt". Marking one like it again suggests a budget rule
  instead, which leaves such charges out every month.
  *Paid cash* on a receipt with no bank charge marks it as paid in cash (kept with the receipt): it leaves
  reconciliation, and budget's *Update budget* adds it to the budget sheet's Cash tab (from
  `GET /api/reconcile/cash`, each receipt once, "receipt #17" in the Note). *Undo* under "Paid cash" puts it back;
  a Cash tab row already written stays.
- **Budget Lines.** A product can have a budget Line (one of budget's categories that come with receipts), set
  while confirming a match on *Items* or on the product page. Budget's *Update budget* splits a charge by its
  receipt's items, from `GET /api/reconcile/splits`; items with no Line, and tax, stay in the charge's own
  category.

### Load times

Every request is logged with its time and where the time went, e.g.
`GET /api/images/12?w=400 200 15 KB 9 ms (ready-made)` or `... 310 ms (photo from Immich 210 ms, shrunk 74 ms)`.
The pages also report what the phone saw, network included, e.g.
`phone /products: page 1.8 s; 24 photos median 120 ms, slowest 900 ms (/api/images/5?w=400, 41 KB)`.
`/stats` (linked from the home page; JSON at `/api/stats`) sums up the last 2000 of each: median, 95th
percentile and slowest per kind of request, how often photos were ready-made, shrunk or fetched from Immich,
and the slowest requests. Watch them with `docker logs -f photo-ocr`.

Saving or approving a receipt is timed in parts too (`checks`, `error log`, `item matches`), and never waits
on the model: product suggestions from the model are made by the background worker, once per receipt line.

Pages never load the original photos: they ask for copies 400 or 1200 pixels wide (`/api/images/{id}?w=`),
which the worker makes as soon as a photo arrives and keeps in `~/photo-ocr/cache/sized/`.

## The bake-off (phase 1)

`bakeoff.py` runs each candidate engine on hand-labeled photos, 25 to 30 receipts plus some products, and
scores the results. It needs Python 3.10+ and the standard library; Pillow is optional but recommended,
because without it phone photos go to vision models unrotated and full size.

| Engine (`engines.json`) | How it reads |
|---|---|
| `qwen3-vl-8b` | All photos of the receipt or product in one request to a vision model; JSON back |
| `paddleocr-vl+llm` | PaddleOCR-VL transcribes each photo (`OCR:` prompt); a text model structures it |
| `paddleocr+llm` | PaddleOCR text with per-line confidence; a text model structures it |
| `doctr+llm` | docTR, the same way |
| `tesseract+llm` | Tesseract, the same way (baseline) |

These candidates came from web roundups and haven't been tried on these photos; the bake-off decides, and
it may pick different engines for receipts and products. Every model is reached through the workstation's
llama.cpp server in router mode (one endpoint; the request's `model` field picks a section of its preset
file, and `--models-max 1` keeps one model on the GPU at a time). The `model` names in `engines.json` must
match the preset's section names; `qwen3-vl-8b` and `paddleocr-vl` are both there.

### 1. Build the test set

```bash
cd ~/develai/ScratchPatch/photo-ocr
python bakeoff.py add ~/Downloads/IMG_0412.jpg --tags thermal,faded
python bakeoff.py add IMG_0413.jpg IMG_0414.jpg IMG_0415.jpg --tags long   # one receipt, top to bottom
python bakeoff.py add --product front.jpg back.jpg                          # one product
```

Each receipt gets a folder `r001`, `r002`, …, and each product `p001`, `p002`, …, under
`~/photo-ocr/bakeoff/set/` (or `PHOTO_OCR_BAKEOFF_HOME`), with the photos numbered in order. Items with more
than one photo are tagged `multi-photo` automatically. Include crumpled, faded, thermal-paper and long
receipts. Photos must be JPEG, PNG or WebP, so export HEIC as JPEG first. They stay out of the repo.

### 2. Label it

A receipt's `label.json`:

```json
{
  "store": ["Giant Eagle", "GIANT EAGLE #4"],
  "date": "2026-10-12",
  "tax": "0.42",
  "total": "7.19",
  "items": [
    {"name": "BANANAS", "quantity": 1, "price": "1.29"},
    {"name": "MILK 2% GAL", "price": "3.99"},
    {"name": "BONUS SAVINGS", "price": "-1.00"}
  ]
}
```

- `store`: one name, or a list of accepted spellings. Matching ignores case and punctuation.
- `price`: the amount printed on that line (the line total). Discounts and coupons are items with a
  negative price, and deposits and bag fees are items too, so that items + tax = total.
- Leave out payment, change and loyalty lines.

A product's `label.json`:

```json
{"name": "Whole milk", "brand": "Great Value", "size": "1 gal"}
```

- `name`: what the product is, without brand or size. `brand` and `size` may be `null`.
- `size`: amount and unit as printed; "12 FL. OZ" and "12 fl oz" count as the same, and a pack keeps its
  count ("12 x 12 fl oz").

To save typing, run one engine first and start from its output: `python bakeoff.py label qwen3-vl-8b`
writes `label.draft.json` next to each unlabeled item. Correct the draft against the photos, then rename it
to `label.json`. Then run:

```bash
python bakeoff.py check      # unparseable values, implausible dates, items + tax != total, product sizes
```

Approved readings from the service join the set too: `python web.py export-labels` writes `sNNNN`
(receipts) and `psNNNN` (products) folders.

### 3. Run and score

```bash
python bakeoff.py run qwen3-vl-8b          # one engine
python bakeoff.py run --all                # every engine in engines.json, one after another
python bakeoff.py score                    # writes ~/photo-ocr/bakeoff/results/report.md
```

The model server comes from `PHOTO_OCR_LLM_URL`, falling back to `LLM_URL`; the OCR engines' text model from
`PHOTO_OCR_TEXT_MODEL`, default `qwen3-vl-8b`; and the key from `LLM_API_KEY`.

Each engine's output is saved per item in `results/<engine>@<prompt version>/<item>.json` (a changed prompt is
run afresh), holding the raw reply, the parsed
JSON, the seconds taken and any OCR lines with confidence (the `engine_runs` table of the PRD). Re-running
skips items that are already done; use `--force` to redo them, or `--receipt r007` (or `p002`) for one. OCR
engines first OCR every item and then structure every item, so the GPU swaps models once per run. Because
the first request also loads the model, compare engines on median seconds.

The report has a section per kind:

- **Receipts** (scoring follows the PRD): total, date, store and tax must match exactly; a line item counts
  as found when its name is at least 60% similar (`--name-threshold`) and its price is within a cent. Per
  engine: field accuracy, line-item precision / recall / F1, receipts fully right, seconds, and how far the
  items + tax = total check alone can be trusted. Then accuracy by condition (thermal, faded, …), engine
  pairs (are they right when they agree?) and per receipt.
- **Products:** name at least 80% similar, brand and size equal once normalized. Per engine: name, brand,
  size, all right, seconds; then per product.

Receipts also get **errors by category**, the same categories the service logs (see *Reading errors*), and
the date counts as right when the date labeled is a reading of the date the model says is printed.

**Receipt prompt history** (bake-off on 46 approved receipts, 2026-12-12):

| Prompt | Change | Fully right | Line errors | Verdict |
|---|---|---|---|---|
| `5f647367` | summary lines aren't items; a savings field | 80% | 9 | good |
| `3b79c2c2` | overlap only where photos meet; the same text twice is two items | 80% | 9 | **live** |
| `2eca1f64` | "every printed line is its own item, never merge or skip" | 54% | 81 | withdrawn: copied headings, savings and specials lines as items |
| `8c70d48f` | what is an item and what isn't (no store named) | not yet measured | | candidate |

**Comparing prompts** before deploying one: past prompts are kept in `prompts/receipt-<version>.txt` (the
version is what the review page shows). Run the current prompt and an older one over the same set; each
prompt's results are a column of their own in the report:

```bash
python web.py export-labels                     # every receipt approved so far joins the set
python bakeoff.py run qwen3-vl-8b               # the current prompt
python bakeoff.py run qwen3-vl-8b --prompt prompts/receipt-17d7e433.txt   # the one before
python bakeoff.py score
```

### Bake-off with Docker

```bash
cd ~/develai/ScratchPatch/photo-ocr
docker compose build                                 # Tesseract built in; see Dockerfile for the others
docker compose run --rm bakeoff run --all
docker compose run --rm bakeoff score
```

### Installing the OCR back ends (outside Docker)

- Tesseract: `sudo apt install tesseract-ocr`
- docTR: `pip install "python-doctr[torch]"`
- PaddleOCR: `pip install paddleocr paddlepaddle-gpu` (the `paddlepaddle` CPU build also works). Both
  PaddleOCR 2.x and 3.x APIs are handled, but neither has been run here yet.
- PaddleOCR-VL: in the workstation's llama.cpp preset (`[paddleocr-vl]`). It takes one image per request and
  fixed task prompts such as `OCR:`, which is how `engines.json` calls it.

## Tests

```bash
cd photo-ocr && pytest -q
```

They use stand-ins for llama-server, Immich and Google (`tests/fakes.py`), so they need no GPU, models,
accounts or OCR installs.

The notes tests (`tests/test_notes.py`) need a Postgres they may create databases on: `NOTES_TEST_DSN`,
default `postgresql://postgres@127.0.0.1:5432/postgres`. Without one they are skipped.

## Not yet tried for real

These were written from the services' documentation and tested only against the stand-ins:

- **Immich API calls** (`immich.py`): written for Immich v3 (the workstation runs v3.3.6). An album's photos
  are listed with `POST /search/metadata` filtered by the album, since v3's album response carries only
  `assetCount`. The `albumIds`, `libraryId` and `page` search fields used there were deprecated in v3.2 (still
  accepted on v3.3.6); their replacements are a filter object and cursor paging. The upload retries without
  the `deviceAssetId`/`deviceId` fields if the server refuses them.
- **Google Photos Picker** (`picker.py`): OAuth, sessions, media items, download.
- **The engines on real photos:** `qwen3-vl-8b` and `paddleocr-vl` load on the workstation but haven't read
  a receipt or product yet; PaddleOCR and docTR haven't been run (Tesseract has). The checks and buckets are
  only as good as the readings; the bake-off measures that.

## Later

- **Lines a store prints that aren't items, learned from review** (option 4, noted 2026-11-09): when a line is
  deleted in review, remember its text as not an item for that store and drop it from later readings in code.
  Wait until the error log shows tuning the prompt has stopped helping: dropping lines in code would also hide
  them from the errors measured.

- **Budget on Postgres, with receipt tags** (noted 2026-11-02): migrate the budget project to a Postgres
  database, and have budget read this project's receipt data so it can tag each bank transaction as having a
  receipt photo or not. That work belongs in budget. Open with it: whether photo-ocr's store moves to the
  same Postgres (the PRD's "SQLite or Postgres?" question), which would let budget read receipts directly
  instead of through this service's API. No Postgres runs on the workstation yet.
- **Several receipts at once: grouping in the photo picker** (option C, noted 2026-11-07): receipts are
  usually several photos each and sometimes come in batches, so Receipt capture should let you group photos
  in the picker. Select a receipt's photos top to bottom, tap **+ Next receipt**, select the next, and so on;
  the check circles show 1a, 1b, 2a, … and one **Add** sends every group. It reuses what Product photo already
  has (`Field.grouped`, one group per item, sent and read as one batch). Product photo keeps its two buttons
  (**1 product** / **N products**, option A), which were tried on the phone and kept.

# Photo OCR

Nine jobs in the **Photo OCR** category are thin screens over the photo OCR service on the AI Workstation
([photo-ocr/API.md](../../../photo-ocr/API.md)), reached over Tailscale. The service reads photos of receipts,
products, handwritten notes and cork boards with the local models, checks the readings and stores them; the phone sends photos and shows lists.
The design is in [photo-ocr/PRD.md](../../../photo-ocr/PRD.md) and, for notes and boards,
[photo-ocr/NOTES-PRD.md](../../../photo-ocr/NOTES-PRD.md).

## Setup

1. On the workstation, start the service and expose it with Tailscale Serve, as in the Tailscale Serve step of
   [photo-ocr/README.md](../../../photo-ocr/README.md). Note the HTTPS address it prints.
2. On the phone, connect Tailscale.
3. Open **Receipt capture**, tap the **tune** icon and set **Photo OCR service URL** to that address, e.g.
   `https://<workstation>.<tailnet>.ts.net:8444`. All nine jobs use this one setting.

When a job opens, it checks `GET /api/health`. If the service doesn't answer, the job says so, and says when
the reason is that the phone isn't on Tailscale. Errors from the service are shown as the job's error.

## Jobs

| Job | What it does |
|---|---|
| **Receipt capture** | Tap **Take photos** to photograph the receipt with TaskDeck's camera: shaded bands mark the left and right receipt edges (fill the width with the receipt), and after the first photo the bottom of the last photo shows faded at the top, to line up with so each photo overlaps the one before. Photos taken so far run along the top (tap one to see it large, retake it or delete it); ✓ finishes the receipt, ✕ asks before throwing photos away, and the flash switches off/auto/on. These photos are kept only in TaskDeck's own storage and deleted once the receipt is sent (never added to the gallery). Take photos needs the TaskDeck APK built with the camera plugin (Settings → App updates); without it, it says so. Or tap **Add…** to pick photos (.jpg, .jpeg, .png, .webp) from a grid of the phone's photos, like Google Photos: it opens at Photos (the camera folder, DCIM), newest first under day headings, with Camera, Screenshots and other folders as buttons. Tap photos in order from the top of the receipt to the bottom; each gets a numbered check, and the top bar shows how many with **Add**, clear and select all. Long-press a photo to see it large. Add an optional note. Thumbnails appear under the field as soon as photos are chosen. **Send receipt** uploads them as one receipt, then waits (up to 5 minutes, asking every 3 seconds; Cancel stops the wait) while the workstation reads it. The result shows the photos as thumbnails beside what was read: store and location, date, total, tax, number of items, whether every check passed and, if not, why (e.g. "new store: Giant Eagle", or items + tax not matching the total), which engine read it and how long it took, the line items with their prices, items + tax against the total, and the review page as a link. Tap a thumbnail to compare the reading with the photo at full size. If the reading isn't done in time, the result says so; the review page shows it later. |
| **Review queue** | Counts, then every receipt and product whose reading needs a person: for a receipt its store, date, total, bucket and the fields to check; for a product its name, brand, size and the fields to check. Readings in the retake bucket say a new photo is needed. Review them on the `/review` page. |
| **Unmatched items** | Receipt lines not yet matched to a product, as "text (store, date, price) → suggestion". **Accept suggestions** matches every item whose suggestion scores 90% or more; the preview lists exactly those first. The service then matches the same text automatically, on other receipts too. Match the rest on the `/items` page. |
| **Product photo** | **Take photos** opens TaskDeck's camera (no receipt guides); each time is one product, its main photo first, and the photos stay in TaskDeck's storage until sent, never in the gallery or Google Photos. Or pick photos with the same photo grid. With several selected, the top bar offers **1 product** (they are all one product, e.g. its front and label) and **N products** (each photo is its own product); picking again adds more products. The field shows the thumbnails under "Product 1", "Product 2", …. **Send products** sends each product, waits for all the readings together, and shows them: for one product, the photos beside the name, brand and size, whether every check passed and the fields to check; for several, one line each, in the order picked, beside the first photo of each. A product the service refuses is listed as not sent; the others still go. A doubtful reading also shows up in the review queue. |
| **Handwritten note** | Photos of handwritten notes: **Take photos** opens TaskDeck's camera without the receipt guides (each session is one note), or **Add…** picks photos with the photo grid, where **1 note** keeps the selected pages together and **N notes** makes each photo its own note. Optional **Event** (where it was written) and **Written on** (YYYY-MM-DD; empty takes the photo's date). **Send notes** sends each note, waits for the readings, and shows the transcript beside the photos, the words the model wasn't sure of (it marks them like `[DEV?]`), and the review page, where the transcript is fixed against the photo and approved. Camera photos are deleted once sent; the workstation keeps the originals in Postgres. Notes need the service's notes database (photo-ocr/README.md, Handwritten notes). |
| **Cork board** | One board from one or more photos (all the photos are one board), with the board's **name** (use the same name each time) and an optional **As of** date. The result and review page as for a note; the transcript has a section per card or page on the board. |
| **Find product** | Is it in the catalog already? Words of its name or brand (all must match), or the number under its barcode; empty lists the whole catalog. Each match shows its main photo (as set on the product page), its UPC, how often it was bought and a link to its page; up to 12 are shown. |
| **Shopping list** | Products that are due, with how many days overdue, the usual store, the last price and the best price and store. |
| **Reconciliation** | Matches receipts to bank charges, then lists receipts with no bank charge and charges with no receipt. Bank charges come from the budget store, which the service reads on every run; bank exports are imported in the budget project, not here. No inputs. Match the leftovers by hand on the `/reconcile` page. |

Before uploading, the photo jobs ask the service which photos it already has (by a checksum of the picture that
ignores its metadata, so a copy rotated in the gallery counts too) and upload nothing already sent: Receipt
capture stops with where the photo went (e.g. "a.jpg was already sent: receipt #12" and its link); Product
photo, Handwritten note and Cork board list it as not sent and send the rest.

Amounts come from the service in cents and are shown in dollars.

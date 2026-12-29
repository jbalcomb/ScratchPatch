"""The photo OCR service's work, without the HTTP: photos of receipts and products in, records out (PRD.md).

web.py serves this over HTTP; a background worker (Service.work_once in a loop) parses what's pending and
watches Immich for new photos.
"""
import json
import logging
import os
import re
import shutil
import threading
from datetime import date
from pathlib import Path

import catalog
import errors
import timing
import checks
import immich
import notes as notes_mod
import photohash
import upc
import reconcile
from db import Store, loads, now
import parsing
from parsing import load_engines, norm_store, ocr_photos, parse_photos

log = logging.getLogger("photo-ocr")
HERE = Path(__file__).resolve().parent
ALBUMS = {"receipts": os.environ.get("PHOTO_OCR_RECEIPTS_ALBUM", "Receipts"),
          "products": os.environ.get("PHOTO_OCR_PRODUCTS_ALBUM", "Products")}


class NotFound(Exception):
    pass


class Service:
    def __init__(self, home, engines_path=None, photos=None, env=None):
        env = os.environ if env is None else env
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.cache = self.home / "cache"
        self.cache.mkdir(exist_ok=True)
        self.store = Store(self.home / "photo-ocr.db")
        self.photos = photos if photos is not None else immich.from_env(self.home)
        self.engines = load_engines(engines_path or env.get("PHOTO_OCR_ENGINES") or HERE / "engines.json")
        # Which engines read each kind of photo; the first one's reading is used, the others are second opinions.
        self.parse_engines = self._engine_list(env, "PHOTO_OCR_RECEIPT_ENGINE", [next(iter(self.engines))])
        self.product_engines = self._engine_list(env, "PHOTO_OCR_PRODUCT_ENGINE", [e["name"] for e in self.parse_engines])
        url = env.get("PHOTO_OCR_LLM_URL") or env.get("LLM_URL")
        self.text_engine = {"name": "text", "kind": "text", "url": url,
                            # The vision model also does text, so receipt work never swaps the coding model in.
                            "model": env.get("PHOTO_OCR_TEXT_MODEL") or "qwen3-vl-8b"} if url else None
        self.library_id = env.get("IMMICH_LIBRARY_ID")
        self.budget_db = env.get("BUDGET_DB") or str(Path.home() / "budget" / "budget.db")
        self.wake = threading.Event()
        self.work_lock = threading.Lock()
        # Handwritten notes and cork boards (NOTES-PRD.md): in Postgres, when NOTES_DATABASE_URL says where.
        self.note_engines = [e for e in self._engine_list(env, "PHOTO_OCR_NOTE_ENGINE", [e["name"] for e in self.parse_engines])
                             if e["kind"] == "vlm"]
        dsn = env.get("NOTES_DATABASE_URL")
        self.notes = notes_mod.Notes(dsn, self.cache / "notes", self.note_engines) if dsn else None

    def _engine_list(self, env, var, default):
        names = [n.strip() for n in (env.get(var) or "").split(",") if n.strip()] or default
        unknown = [n for n in names if n not in self.engines]
        if unknown:
            raise ValueError(f"{var} names {', '.join(unknown)}, not in engines.json ({', '.join(self.engines)})")
        return [self.engines[n] for n in names]

    # ------------------------------------------------------------ photos

    def known_photos(self, hashes):
        """Which of these photos (photohash.content_hash) are already stored, and where: {hash: {kind, id, url}}.
        The phone asks before uploading."""
        out = {}
        for h in dict.fromkeys(str(x) for x in hashes or [] if x):
            img = self.store.one("SELECT receipt_id, product_id FROM images WHERE content_hash = ? ORDER BY id LIMIT 1", h)
            if img and img["receipt_id"]:
                out[h] = {"kind": "receipt", "id": img["receipt_id"], "url": f"/review/{img['receipt_id']}"}
            elif img and img["product_id"]:
                out[h] = {"kind": "product", "id": img["product_id"], "url": f"/products/{img['product_id']}"}
            elif img:
                out[h] = {"kind": "photo", "id": None, "url": None}
            elif self.notes is not None:
                nid = self.notes.note_with_photo(h)
                if nid:
                    out[h] = {"kind": "note", "id": nid, "url": f"/notes/{nid}"}
        return out

    def _where(self, h):
        w = self.known_photos([h]).get(h)
        return f"{w['kind']} #{w['id']}" if w and w["id"] else (w["kind"] if w else "")

    def _add_image(self, data, filename, album, via, receipt_id=None, product_id=None, position=None, asset_id=None):
        content_hash = photohash.content_hash(data) if data is not None else None
        if content_hash:  # checked here, before the upload: the same picture, even re-tagged or re-dated
            dup = self.store.one("SELECT id FROM images WHERE content_hash = ?", content_hash)
            if dup:
                raise ValueError(f"{filename} is already stored ({self._where(content_hash)})")
        if asset_id is None:
            asset_id = self.photos.upload(data, filename, album=ALBUMS[album])
        if self.store.one("SELECT id FROM images WHERE immich_asset_id = ?", asset_id):
            raise ValueError(f"{filename} is already stored (Immich has the same photo)")
        cache_path = None
        if data is not None:
            cache_path = str(self.cache / f"{asset_id}{Path(filename).suffix.lower() or '.jpg'}")
            Path(cache_path).write_bytes(data)
        return self.store.x(
            "INSERT INTO images (receipt_id, product_id, position, immich_asset_id, album, via, source_path, cache_path, "
            "content_hash, added_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", receipt_id, product_id, position, asset_id,
            album, via, filename, cache_path, content_hash, now())

    def hash_photos(self, limit=25):
        """Background work: the checksum of photos stored before it was kept (fetched from Immich if need be)."""
        done = 0
        for img in self.store.q("SELECT id FROM images WHERE content_hash IS NULL ORDER BY id DESC LIMIT ?", limit):
            try:
                h = photohash.content_hash(self.image_path(img["id"]).read_bytes())
            except Exception as e:  # noqa: BLE001 - Immich down, file gone: try again next round
                log.warning("image %s: no checksum yet: %s", img["id"], e)
                continue
            self.store.x("UPDATE images SET content_hash = ? WHERE id = ?", h, img["id"])
            done += 1
        return done

    def turn_image(self, image_id, degrees):
        """How far a photo is turned (clockwise) to make it upright, for pages and the next reading. The photo
        itself, and its checksum, never change."""
        if degrees not in (0, 90, 180, 270):
            raise ValueError("turn must be 0, 90, 180 or 270")
        img = self.store.one("SELECT id, receipt_id, product_id FROM images WHERE id = ?", image_id)
        if not img:
            raise NotFound(f"no image {image_id}")
        self.store.x("UPDATE images SET turn = ? WHERE id = ?", degrees, image_id)
        return {"id": image_id, "turn": degrees, "receipt_id": img["receipt_id"], "product_id": img["product_id"]}

    def model_photo(self, image_id):
        """The file a model reads: the photo itself, or an upright copy when it was turned by hand."""
        img = self.store.one("SELECT turn FROM images WHERE id = ?", image_id)
        original = self.image_path(image_id)
        if not img or not img["turn"]:
            return original
        turned = self.cache / "turned" / f"{image_id}-t{img['turn']}.jpg"
        if not turned.exists():
            from PIL import Image, ImageOps
            with Image.open(original) as im:
                im = ImageOps.exif_transpose(im).rotate(-img["turn"], expand=True)
                turned.parent.mkdir(exist_ok=True)
                tmp = turned.with_suffix(".part")
                im.convert("RGB").save(tmp, "JPEG", quality=92)
                tmp.replace(turned)
        return turned

    def image_path(self, image_id):
        """A local file for a stored photo, fetched from Immich the first time."""
        img = self.store.one("SELECT * FROM images WHERE id = ?", image_id)
        if not img:
            raise NotFound(f"no image {image_id}")
        if img["cache_path"] and Path(img["cache_path"]).exists():
            return Path(img["cache_path"])
        suffix = Path(img["source_path"] or "").suffix.lower() or ".jpg"
        path = self.cache / f"{img['immich_asset_id']}{suffix}"
        with timing.Timer("photo from Immich"):
            path.write_bytes(self.photos.download(img["immich_asset_id"]))
        self.store.x("UPDATE images SET cache_path = ? WHERE id = ?", str(path), image_id)
        return path

    SIZES = (200, 400, 800, 1200, 1600)  # widths a page can ask for; anything else rounds up to one of these

    def image_resized(self, image_id, width):
        """A smaller copy of a stored photo for a page: at most ``width`` wide, turned upright (EXIF), JPEG.
        Made once, then kept in the cache. The original when Pillow can't (or the photo is already small)."""
        original = self.image_path(image_id)
        w = next((s for s in self.SIZES if s >= width), self.SIZES[-1])
        turn = self._turn_of(image_id)
        sized = self.cache / "sized" / (f"{image_id}-{w}.jpg" if not turn else f"{image_id}-{w}-t{turn}.jpg")
        if sized.exists():
            timing.note("ready-made")
            return sized
        try:
            from PIL import Image, ImageOps
        except ImportError:
            return original
        try:
            with timing.Timer("shrunk"), Image.open(original) as im:
                if im.format == "JPEG":
                    im.draft("RGB", (w, w))  # decode at 1/2, 1/4 or 1/8 size when that is still at least w: far faster
                im = ImageOps.exif_transpose(im)
                if turn:
                    im = im.rotate(-turn, expand=True)
                if im.width > w:
                    im = im.resize((w, round(im.height * w / im.width)), Image.LANCZOS)
                sized.parent.mkdir(exist_ok=True)
                tmp = sized.with_suffix(".part")
                im.convert("RGB").save(tmp, "JPEG", quality=82, optimize=True)
                tmp.replace(sized)
        except Exception as e:  # noqa: BLE001 - a photo Pillow can't read: send the original
            log.warning("image %s: no smaller copy: %s", image_id, e)
            return original
        return sized

    def _turn_of(self, image_id):
        img = self.store.one("SELECT turn FROM images WHERE id = ?", image_id)
        return img["turn"] if img else 0

    PAGE_SIZES = (400, 1200)  # what the pages ask for: the gallery's tiles and the photo beside the fields

    def make_page_copies(self, limit=50):
        """Background work: the copies the pages will ask for, made before anyone opens a page."""
        made = 0
        for img in self.store.q("SELECT id, turn FROM images ORDER BY id DESC"):
            for w in self.PAGE_SIZES:
                if made >= limit:
                    return made
                name = f"{img['id']}-{w}.jpg" if not img["turn"] else f"{img['id']}-{w}-t{img['turn']}.jpg"
                if not (self.cache / "sized" / name).exists():
                    try:
                        self.image_resized(img["id"], w)
                        made += 1
                    except Exception as e:  # noqa: BLE001 - e.g. Immich down: the page makes it later
                        log.warning("image %s: no copy for pages yet: %s", img["id"], e)
                        break
        return made

    def receipt_photos(self, receipt_id):
        return [self.model_photo(i["id"]) for i in
                self.store.q("SELECT id FROM images WHERE receipt_id = ? ORDER BY position, id", receipt_id)]

    def product_photos(self, product_id):
        return [self.model_photo(i["id"]) for i in
                self.store.q("SELECT id FROM images WHERE product_id = ? ORDER BY position, id", product_id)]

    # ------------------------------------------------------------ receipts in

    def create_receipt(self, photos, via="capture", source="in-store", note=None, asset_ids=None):
        """photos: [(filename, bytes)] in order, top of the receipt first -> receipt id. One receipt, many photos."""
        if not photos:
            raise ValueError("no photos")
        rid = self.store.x("INSERT INTO receipts (created_at, status, source, note) VALUES (?, 'pending', ?, ?)",
                           now(), source, note)
        try:
            for n, (filename, data) in enumerate(photos, 1):
                self._add_image(data, filename, "receipts", via, receipt_id=rid, position=n,
                                asset_id=asset_ids[n - 1] if asset_ids else None)
        except Exception:
            self.store.x("DELETE FROM receipts WHERE id = ?", rid)
            raise
        self.wake.set()
        return rid

    def add_photos(self, rid, photos, via="capture"):
        self._receipt_row(rid)
        last = self.store.one("SELECT COALESCE(MAX(position), 0) AS n FROM images WHERE receipt_id = ?", rid)["n"]
        for n, (filename, data) in enumerate(photos, last + 1):
            self._add_image(data, filename, "receipts", via, receipt_id=rid, position=n)
        self.reparse(rid)
        return self.store.one("SELECT COUNT(*) AS n FROM images WHERE receipt_id = ?", rid)["n"]

    def reparse(self, rid):
        self._receipt_row(rid)
        self.store.x("UPDATE receipts SET status = 'pending', bucket = NULL, error = NULL, approved_at = NULL WHERE id = ?", rid)
        self.wake.set()

    def merge(self, rid, into):
        """rid's photos go after into's; rid is removed and into parsed again."""
        if rid == into:
            raise ValueError("can't merge a receipt into itself")
        self._receipt_row(rid), self._receipt_row(into)
        with self.store.tx():
            last = self.store.one("SELECT COALESCE(MAX(position), 0) AS n FROM images WHERE receipt_id = ?", into)["n"]
            for n, img in enumerate(self.store.q("SELECT id FROM images WHERE receipt_id = ? ORDER BY position", rid), last + 1):
                self.store.x("UPDATE images SET receipt_id = ?, position = ? WHERE id = ?", into, n, img["id"])
            self.store.x("DELETE FROM receipts WHERE id = ?", rid)
        self.reparse(into)

    def delete(self, rid):
        self._receipt_row(rid)
        self.store.x("DELETE FROM receipts WHERE id = ?", rid)

    # ------------------------------------------------------------ parsing

    def known_stores(self):
        """{normalized store name: its date order (mdy / dmy, or None if not learned yet)}."""
        return {r["norm_name"]: r["date_order"] for r in self.store.q("SELECT norm_name, date_order FROM stores")}

    def _read_batch(self, rows, photos_of, kind, engines):
        """Read a batch of receipts or products: engine by engine (all OCR first), so the GPU swaps models as
        little as possible. -> {id: {engine: run}} for the rows whose photos could be fetched, and
        {id: error} for those with no photos."""
        paths, missing = {}, {}
        for r in rows:
            try:
                paths[r["id"]] = photos_of(r["id"])
            except Exception as e:  # noqa: BLE001 - e.g. Immich is down; try again later
                log.warning("%s %s: photos unavailable: %s", kind, r["id"], e)
                continue
            if not paths[r["id"]]:
                missing[r["id"]] = f"the {kind} has no photos"
                del paths[r["id"]]
        runs = {i: {} for i in paths}
        for engine in engines:
            ocr = {i: ocr_photos(engine, p) for i, p in paths.items()} if engine["kind"] == "ocr_llm" else {}
            for i, p in paths.items():
                runs[i][engine["name"]] = parse_photos(engine, p, kind, ocr=ocr.get(i))
        return runs, missing

    @staticmethod
    def _server_down(run):
        """The model server didn't answer: not the photo's fault, so leave it pending for the next round."""
        return run["parsed"] is None and re.match(r"(URLError|TimeoutError|ConnectionError|ConnectionRefusedError|"
                                                  r"RemoteDisconnected)\b", run["error"] or "")

    def _save_runs(self, runs, receipt_id=None, product_id=None):
        for run in runs.values():
            self.store.x("INSERT INTO engine_runs (receipt_id, product_id, engine, raw_output, parsed_json, ocr_json, prompt, "
                         "prompt_version, error, seconds, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         receipt_id, product_id, run["engine"], run["raw"],
                         json.dumps(run["parsed"]) if run["parsed"] is not None else None,
                         json.dumps(run.get("ocr")) if run.get("ocr") else None, run.get("prompt"),
                         run.get("prompt_version"), run["error"], run["seconds"], now())

    def parse_pending(self, limit=20):
        """Read pending receipts."""
        pending = self.store.q("SELECT * FROM receipts WHERE status = 'pending' ORDER BY id LIMIT ?", limit)
        runs, missing = self._read_batch(pending, self.receipt_photos, "receipt", self.parse_engines)
        for rid, error in missing.items():
            self._fail(rid, error)
        for r in pending:
            if r["id"] in runs:
                self._apply_runs(r, runs[r["id"]])
        return len(pending)

    def _fail(self, rid, error):
        self.store.x("UPDATE receipts SET status = 'failed', error = ? WHERE id = ?", error, rid)

    def _apply_runs(self, receipt, runs):
        rid = receipt["id"]
        primary = next(iter(runs.values()))
        if self._server_down(primary):
            log.warning("receipt %s stays pending, the model server didn't answer: %s", rid, primary["error"])
            return
        self._save_runs(runs, receipt_id=rid)
        if primary["parsed"] is None:
            self._fail(rid, primary["error"] or "no reading")
            return
        # Lines this store prints that aren't items (learned in review) come out before the checks; the reading
        # itself is kept as the model gave it, so the error log still counts them as the model's mistakes.
        raw_store = primary["parsed"].get("store") if isinstance(primary["parsed"], dict) else None
        nonitems = self.nonitems(self._store_key(raw_store if isinstance(raw_store, str) else None))
        reading, removed = self._without_nonitems(primary["parsed"], nonitems)
        others = {name: self._without_nonitems(run["parsed"], nonitems)[0] for name, run in runs.items()
                  if run["parsed"] is not None}
        a = checks.assess(reading, others if len(others) > 1 else {}, self.known_stores(),
                          ocr_lines=primary.get("ocr"))
        rec = a["record"]
        store_name = rec["store"] if isinstance(rec["store"], str) else None
        known = self.store.one("SELECT * FROM stores WHERE norm_name = ?", norm_store(store_name)) if store_name else None
        location = (primary["parsed"].get("location") if isinstance(primary["parsed"], dict) else None) or (known or {}).get("location")
        dup = self._duplicate_check(rid, known["name"] if known else store_name, rec["date"], rec["total"])
        if dup:  # the same receipt scanned again, most likely: a person decides, it isn't saved by itself
            a["checks"].append(dup)
            a["bucket"] = "review" if a["bucket"] == "auto" else a["bucket"]
        status = "approved" if a["bucket"] == "auto" else "parsed"
        with self.store.tx():
            self.store.x("DELETE FROM receipt_items WHERE receipt_id = ?", rid)
            self.store.x(
                "UPDATE receipts SET status = ?, bucket = ?, merchant = ?, merchant_raw = ?, purchase_date = ?, total = ?, "
                "tax = ?, location = ?, engine = ?, checks = ?, confidence = ?, disagreements = ?, error = NULL, "
                "approved_at = ?, auto_removed = ? WHERE id = ?",
                status, a["bucket"], known["name"] if known else store_name, store_name, rec["date"], rec["total"],
                rec["tax"], location, primary["engine"], json.dumps(a["checks"]), json.dumps(a["confidence"]),
                json.dumps(a["disagreements"]), now() if status == "approved" else None,
                json.dumps(removed) if removed else None, rid)
            self._write_items(rid, [{"raw_text": i["name"], "quantity": i["quantity"], "line_total": i["price"]}
                                    for i in rec["items"]], a["confidence"]["items"])
        catalog.match_receipt_items(self.store, rid, self.text_engine)

    def _write_items(self, rid, items, confidence=None):
        for n, it in enumerate(items, 1):
            qty = it.get("quantity")
            qty = float(qty) if isinstance(qty, (int, float)) and not isinstance(qty, bool) else None
            total = it.get("line_total")
            unit = round(total / qty) if total is not None and qty and qty != 1 else None
            self.store.x("INSERT INTO receipt_items (receipt_id, position, raw_text, quantity, unit_price, line_total, confidence) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", rid, n, str(it.get("raw_text") or "").strip(), qty, unit, total, confidence)

    # ------------------------------------------------------------ review

    def _receipt_row(self, rid):
        r = self.store.one("SELECT * FROM receipts WHERE id = ?", rid)
        if not r:
            raise NotFound(f"no receipt {rid}")
        return r

    def summary(self, r):
        conf = loads(r["confidence"], {})
        counts = self.store.one("SELECT (SELECT COUNT(*) FROM images WHERE receipt_id = ?) AS photos, "
                                "(SELECT COUNT(*) FROM receipt_items WHERE receipt_id = ?) AS items", r["id"], r["id"])
        return {"id": r["id"], "status": r["status"], "bucket": r["bucket"], "merchant": r["merchant"],
                "purchase_date": r["purchase_date"], "total": r["total"], "tax": r["tax"], "source": r["source"],
                "photos": counts["photos"], "items": counts["items"],
                "suspect": [f for f in checks.FIELDS if conf.get(f, 1) < 0.9] if r["status"] == "parsed" else [],
                "created_at": r["created_at"], "url": f"/review/{r['id']}"}

    def list_receipts(self, bucket=None, status=None, limit=50):
        sql, args = "SELECT * FROM receipts WHERE 1 = 1", []
        if bucket:
            sql, args = sql + " AND bucket = ?", args + [bucket]
        if status:
            sql, args = sql + " AND status = ?", args + [status]
        return [self.summary(r) for r in self.store.q(sql + " ORDER BY id DESC LIMIT ?", *args, int(limit))]

    def receipt(self, rid):
        r = self._receipt_row(rid)
        out = self.summary(r)
        out.update({
            "location": r["location"], "error": r["error"], "note": r["note"], "merchant_raw": r["merchant_raw"],
            "auto_removed": loads(r["auto_removed"], []),
            "images": [{"id": i["id"], "position": i["position"], "turn": i["turn"], "url": f"/api/images/{i['id']}"}
                       for i in self.store.q("SELECT id, position, turn FROM images WHERE receipt_id = ? ORDER BY position",
                                             rid)],
            "items": self.store.q(
                "SELECT i.id, i.position, i.raw_text, i.quantity, i.unit_price, i.line_total, i.product_id, "
                "p.name AS product_name, i.match, i.confidence FROM receipt_items i LEFT JOIN products p ON p.id = i.product_id "
                "WHERE i.receipt_id = ? ORDER BY i.position", rid),
            "checks": loads(r["checks"], []), "confidence": loads(r["confidence"], {}),
            "disagreements": loads(r["disagreements"], {}),
            "runs": self.store.q("SELECT id, engine, seconds, error, prompt_version, created_at FROM engine_runs "
                                 "WHERE receipt_id = ? ORDER BY id DESC LIMIT 4", rid),
        })
        return out

    def receipt_runs(self, rid):
        """Every reading of a receipt, newest first, in full: the prompt sent, the raw reply, what was parsed
        from it (including the date exactly as printed), the engine, the time taken. For debugging."""
        self._receipt_row(rid)
        out, known = [], self.known_stores()
        for r in self.store.q("SELECT * FROM engine_runs WHERE receipt_id = ? ORDER BY id DESC", rid):
            parsed = loads(r["parsed_json"], None)
            out.append({"id": r["id"], "at": r["created_at"], "engine": r["engine"], "seconds": r["seconds"],
                        "error": r["error"], "prompt_version": r["prompt_version"], "prompt": r["prompt"],
                        "raw": r["raw_output"],
                        "date_printed": parsed.get("date_printed") if isinstance(parsed, dict) else None,
                        "date": parsing.normalize(parsed, checks.store_date_order(parsed, known))["date"]
                                if isinstance(parsed, dict) else None})
        return out

    def ask(self, rid, question):
        """Debugging: the receipt's photos and a free question to a vision engine; nothing is saved."""
        question = str(question or "").strip()
        if not question:
            raise ValueError("type a question")
        engine = next((e for e in self.parse_engines + self.product_engines if e["kind"] == "vlm"),
                      next((e for e in self.engines.values() if e["kind"] == "vlm"), None))
        if engine is None:
            raise ValueError("no vision engine in engines.json to ask")
        answer, seconds = parsing.ask(engine, self.receipt_photos(rid), question)
        log.info("asked %s about receipt %s (%.1f s): %r -> %r", engine["name"], rid, seconds, question[:200], answer[:500])
        return {"engine": engine["name"], "seconds": seconds, "question": question, "answer": answer}

    def edit(self, rid, data):
        """Hand edits from the review page; every change is kept as a correction. approve: accept it."""
        r = self._receipt_row(rid)
        fields = {"merchant": str, "purchase_date": str, "total": int, "tax": int, "location": str}
        with self.store.tx():
            for f, kind in fields.items():
                if f not in data:
                    continue
                v = data[f]
                if v in ("", None):
                    v = None
                elif kind is int:
                    if isinstance(v, bool) or not isinstance(v, (int, float)):
                        raise ValueError(f"{f} must be a number of cents")
                    v = int(v)
                elif f == "purchase_date":
                    try:
                        v = date.fromisoformat(str(v)).isoformat()
                    except ValueError:
                        raise ValueError("purchase_date must be YYYY-MM-DD") from None
                else:
                    v = str(v).strip()
                if v != r[f]:
                    self.store.x("INSERT INTO corrections (receipt_id, field, before, after, at) VALUES (?, ?, ?, ?, ?)",
                                 rid, f, None if r[f] is None else str(r[f]), None if v is None else str(v), now())
                    self.store.x(f"UPDATE receipts SET {f} = ? WHERE id = ?", v, rid)
            if "items" in data:
                old = [{"raw_text": i["raw_text"], "quantity": i["quantity"], "line_total": i["line_total"]}
                       for i in self.store.q("SELECT * FROM receipt_items WHERE receipt_id = ? ORDER BY position", rid)]
                new = [{"raw_text": str(i.get("raw_text") or "").strip(), "quantity": i.get("quantity"),
                        "line_total": i.get("line_total")} for i in data["items"]]
                for i in new:
                    lt = i["line_total"]
                    if lt is not None and (isinstance(lt, bool) or not isinstance(lt, (int, float))):
                        raise ValueError("item line_total must be a number of cents")
                    i["line_total"] = None if lt is None else int(lt)
                if new != old:
                    keep = {i["raw_text"]: i for i in self.store.q(
                        "SELECT raw_text, product_id, match FROM receipt_items WHERE receipt_id = ? AND match IS NOT NULL", rid)}
                    self.store.x("INSERT INTO corrections (receipt_id, field, before, after, at) VALUES (?, 'items', ?, ?, ?)",
                                 rid, json.dumps(old), json.dumps(new), now())
                    self.store.x("DELETE FROM receipt_items WHERE receipt_id = ?", rid)
                    self._write_items(rid, new, 1.0)
                    for raw, k in keep.items():
                        self.store.x("UPDATE receipt_items SET product_id = ?, match = ? WHERE receipt_id = ? AND raw_text = ?",
                                     k["product_id"], k["match"], rid, raw)
            with timing.Timer("checks"):
                self._recheck(rid)
            if data.get("approve"):
                r = self._receipt_row(rid)
                self.store.x("UPDATE receipts SET status = 'approved', approved_at = ? WHERE id = ?", now(), rid)
                if r["merchant"]:
                    self.store.x("INSERT INTO stores (norm_name, name, location) VALUES (?, ?, ?) ON CONFLICT(norm_name) "
                                 "DO UPDATE SET location = COALESCE(excluded.location, stores.location)",
                                 norm_store(r["merchant"]), r["merchant"], r["location"])
                    if r["merchant_raw"] and norm_store(r["merchant_raw"]) != norm_store(r["merchant"]):
                        # The spelling the engine read is this store from now on, too.
                        self.store.x("INSERT OR IGNORE INTO stores (norm_name, name, location) VALUES (?, ?, ?)",
                                     norm_store(r["merchant_raw"]), r["merchant"], r["location"])
                    with timing.Timer("error log"):
                        found = self._record_errors(r, data.get("used_fixes") or [])  # before learning: as read
                    self._learn_nonitems(r, found or [])
                    self._learn_date_order(r)
        with timing.Timer("item matches"):
            # aliases and text suggestions only: the model's suggestions are made by the worker, not while you wait
            catalog.match_receipt_items(self.store, rid)
        self.wake.set()
        return self.receipt(rid)

    def _recheck(self, rid):
        """The checks again, on the receipt as it stands after hand edits (they were made on the model's reading).
        The bucket stays: it says how the reading went; the checks say how the receipt is now."""
        r = self._receipt_row(rid)
        run = self._primary_run(r)
        read = loads(run["parsed_json"], {}) if run else {}
        dollars = lambda c: None if c is None else c / 100  # noqa: E731
        now_ = {"store": r["merchant"], "date": r["purchase_date"], "tax": dollars(r["tax"]), "total": dollars(r["total"]),
                "savings": read.get("savings") if isinstance(read, dict) else None,
                "items": [{"name": i["raw_text"], "price": dollars(i["line_total"])} for i in self.store.q(
                    "SELECT raw_text, line_total FROM receipt_items WHERE receipt_id = ? ORDER BY position", rid)]}
        found = checks.assess(now_, {}, self.known_stores())["checks"]
        dup = self._duplicate_check(rid, r["merchant"], r["purchase_date"], r["total"])
        if dup:
            found.append(dup)
        self.store.x("UPDATE receipts SET checks = ? WHERE id = ?", json.dumps(found), rid)

    # ---- lines a store prints that aren't items (SPECIALS, a department heading), learned in review

    NONITEM_CATEGORIES = ("summary_line", "extra_line", "store_nonitem")

    def _store_key(self, name):
        """A store, however its name was read: the normalized canonical name ("MEIJER #262" -> "meijer")."""
        if not name:
            return None
        row = self.store.one("SELECT name FROM stores WHERE norm_name = ?", norm_store(name))
        return norm_store(row["name"] if row else name)

    def nonitems(self, store_key):
        if not store_key:
            return set()
        return {r["line"] for r in self.store.q("SELECT line FROM store_nonitems WHERE store = ? AND rejected = 0",
                                                store_key)}

    @staticmethod
    def _without_nonitems(parsed, nonitems):
        """A reading without the store's non-item lines -> (reading, [{name, price}] taken out)."""
        if not nonitems or not isinstance(parsed, dict) or not isinstance(parsed.get("items"), list):
            return parsed, []
        keep, removed = [], []
        for it in parsed["items"]:
            name = it.get("name") if isinstance(it, dict) else None
            if isinstance(name, str) and parsing.norm_item(name) in nonitems:
                removed.append({"name": name, "price": parsing.to_cents(it.get("price"))})
            else:
                keep.append(it)
        return dict(parsed, items=keep), removed

    def _approved_texts(self, store_key):
        """Item texts on receipts approved from this store: never learned as non-items."""
        rows = self.store.q("SELECT i.raw_text, r.merchant FROM receipt_items i JOIN receipts r ON r.id = i.receipt_id "
                            "WHERE r.status = 'approved'")
        return {parsing.norm_item(x["raw_text"]) for x in rows if self._store_key(x["merchant"]) == store_key}

    def _learn_nonitems(self, r, found):
        """A receipt approved by hand: the lines the model read that you took out (not repeats, not misreads of
        a real item) are lines this store prints that aren't items. An item approved with the same text undoes it."""
        key = self._store_key(r["merchant"])
        if not key:
            return 0
        approved = self._approved_texts(key)
        # approving an item with a text the store's list has: that rule was wrong
        for line in self.nonitems(key) & approved:
            self.store.x("UPDATE store_nonitems SET rejected = 1 WHERE store = ? AND line = ?", key, line)
        n = 0
        for e in found:
            if e["category"] in self.NONITEM_CATEGORIES and e.get("line") and e["line"]["name"]:
                line = parsing.norm_item(e["line"]["name"])
                if line and line not in approved:
                    n += self.store.one("SELECT COUNT(*) AS n FROM store_nonitems WHERE store = ? AND line = ?",
                                        key, line)["n"] == 0
                    self.store.x("INSERT OR IGNORE INTO store_nonitems (store, line, raw_text, receipt_id, created_at) "
                                 "VALUES (?, ?, ?, ?, ?)", key, line, e["line"]["name"], r["id"], now())
        if n:
            log.info("%s: %d more line(s) learned as not items there", r["merchant"], n)
        return n

    def learn_store_nonitems(self):
        """Background work: non-item lines learned from receipts approved by hand before this was kept (from
        the error log). -> how many new ones."""
        import ast
        n = 0
        rows = self.store.q(
            "SELECT DISTINCT e.receipt_id, e.category, e.detail FROM reading_errors e JOIN receipts r ON r.id = e.receipt_id "
            "WHERE r.status = 'approved' AND r.bucket != 'auto' AND e.category IN (?, ?, ?)", *self.NONITEM_CATEGORIES)
        by_receipt = {}
        for x in rows:
            try:
                name = ast.literal_eval(x["detail"].rsplit(" ", 1)[0])
            except (ValueError, SyntaxError):
                continue
            by_receipt.setdefault(x["receipt_id"], []).append({"category": x["category"], "line": {"name": name}})
        for rid, found in by_receipt.items():
            n += self._learn_nonitems(self._receipt_row(rid), found)
        return n

    def put_back(self, rid, name):
        """A line taken out as the store's non-item that is an item after all: back on the receipt, and the store
        no longer takes it out."""
        r = self._receipt_row(rid)
        removed = loads(r["auto_removed"], [])
        line = parsing.norm_item(name)
        back = next((x for x in removed if parsing.norm_item(x["name"]) == line), None)
        if back is None:
            raise ValueError(f"{name!r} wasn't taken out of this receipt")
        key = self._store_key(r["merchant"])
        with self.store.tx():
            self.store.x("UPDATE store_nonitems SET rejected = 1 WHERE store = ? AND line = ?", key, line)
            last = self.store.one("SELECT COALESCE(MAX(position), 0) AS n FROM receipt_items WHERE receipt_id = ?", rid)["n"]
            self.store.x("INSERT INTO receipt_items (receipt_id, position, raw_text, line_total, confidence) "
                         "VALUES (?, ?, ?, ?, 1.0)", rid, last + 1, back["name"], back["price"])
            rest = [x for x in removed if x is not back]
            self.store.x("UPDATE receipts SET auto_removed = ? WHERE id = ?", json.dumps(rest) if rest else None, rid)
            self._recheck(rid)
        return self.receipt(rid)

    # ---- the same receipt scanned again

    def _same_receipts(self, rid, merchant, day, total):
        """Other receipts with the same store (however its name was read), date and total, oldest first."""
        if not merchant or not day or total is None:
            return []
        key = self._store_key(merchant)
        rows = self.store.q("SELECT id, merchant FROM receipts WHERE id != ? AND purchase_date = ? AND total = ? "
                            "AND status != 'failed' ORDER BY id", rid, day, total)
        return [r["id"] for r in rows if self._store_key(r["merchant"]) == key]

    def _duplicate_check(self, rid, merchant, day, total):
        same = self._same_receipts(rid, merchant, day, total)
        if not same:
            return None
        return {"name": "duplicate", "ok": False, "duplicates": same,
                "detail": "possibly the same receipt as " + ", ".join(f"#{n}" for n in same)
                          + " (same store, date and total)"}

    def possible_duplicates(self):
        """Groups of receipts with the same store, date and total: [[summary, ...], ...], newest group first."""
        groups = {}
        for r in self.store.q("SELECT * FROM receipts WHERE status != 'failed' AND purchase_date IS NOT NULL AND "
                              "total IS NOT NULL AND merchant IS NOT NULL ORDER BY id"):
            groups.setdefault((self._store_key(r["merchant"]), r["purchase_date"], r["total"]), []).append(r)
        found = [g for g in groups.values() if len(g) > 1]
        found.sort(key=lambda g: g[0]["purchase_date"], reverse=True)
        return [[self.summary(r) for r in g] for g in found]

    def _primary_run(self, r):
        """The reading a receipt's fields came from: its engine's latest run with JSON."""
        if not r["engine"]:
            return None
        return self.store.one("SELECT id, engine, prompt_version, parsed_json FROM engine_runs WHERE receipt_id = ? AND "
                              "engine = ? AND parsed_json IS NOT NULL ORDER BY id DESC LIMIT 1", r["id"], r["engine"])

    def _truth(self, r):
        """The receipt as approved, in the normalized shape errors.classify compares with."""
        return {"store": r["merchant"], "date": r["purchase_date"], "tax": r["tax"], "total": r["total"],
                "items": [{"name": i["raw_text"], "quantity": i["quantity"], "price": i["line_total"]} for i in
                          self.store.q("SELECT raw_text, quantity, line_total FROM receipt_items WHERE receipt_id = ? "
                                       "ORDER BY position", r["id"])]}

    def _record_errors(self, r, used_fixes=(), known=None):
        """Compare every reading of a receipt with it as approved by hand, and log each error by category.

        Every reading: the one its fields came from, a second engine's, and earlier ones (an older prompt, before
        Read again), each under its own engine and prompt version. -> the errors of the reading used."""
        primary = self._primary_run(r)
        if not primary:
            return None
        truth, known, at = self._truth(r), self.known_stores() if known is None else known, now()
        # lines removed with the sum check's button, as errors.classify describes a line
        fixed = {errors.line(f.get("name"), f.get("price")) for f in used_fixes if isinstance(f, dict)}
        used = []
        for run in self.store.q("SELECT id, engine, prompt_version, parsed_json FROM engine_runs WHERE receipt_id = ? "
                                "AND parsed_json IS NOT NULL", r["id"]):
            parsed = loads(run["parsed_json"], {})
            found = errors.classify(parsed, truth, checks.store_date_order(parsed, known),
                                    nonitems=self.nonitems(self._store_key(r["merchant"])))
            self.store.x("DELETE FROM reading_errors WHERE run_id = ?", run["id"])
            self.store.x("INSERT OR REPLACE INTO reading_reviews (run_id, receipt_id, engine, prompt_version, store, errors, "
                         "at) VALUES (?, ?, ?, ?, ?, ?, ?)", run["id"], r["id"], run["engine"], run["prompt_version"],
                         r["merchant"], len(found), at)
            mine = run["id"] == primary["id"]
            for e in found:
                self.store.x("INSERT INTO reading_errors (run_id, receipt_id, category, detail, found_by, at) "
                             "VALUES (?, ?, ?, ?, ?, ?)", run["id"], r["id"], e["category"], e["detail"],
                             "sum check suggestion" if mine and e["detail"] in fixed else "review", at)
            if mine:
                used = found
        if used:
            log.info("receipt %s reading errors: %s", r["id"], errors.counts(used))
        return used

    def log_reviewed_errors(self):
        """Receipts approved by hand before the error log existed (or since a re-read): compare them now.
        Receipts approved automatically are left out: nobody checked them."""
        todo = self.store.q("SELECT r.* FROM receipts r WHERE r.status = 'approved' AND r.bucket != 'auto' AND EXISTS "
                            "(SELECT 1 FROM engine_runs e LEFT JOIN reading_reviews v ON v.run_id = e.id WHERE "
                            "e.receipt_id = r.id AND e.parsed_json IS NOT NULL AND v.run_id IS NULL)")
        known = self.known_stores()
        with self.store.tx():
            done = [r for r in todo if self._record_errors(r, known=known) is not None]
        return len(done)

    def error_report(self):
        """Reading errors per prompt version, engine and store: readings checked, how many had errors, by category."""
        reviews = self.store.q("SELECT * FROM reading_reviews")
        errs = self.store.q("SELECT e.*, v.prompt_version, v.engine, v.store FROM reading_errors e "
                            "JOIN reading_reviews v ON v.run_id = e.run_id")

        def group(key):
            out = {}
            for v in reviews:
                g = out.setdefault(v[key] or "not recorded", {"readings": 0, "with_errors": 0, "categories": {}})
                g["readings"] += 1
                g["with_errors"] += v["errors"] > 0
            for e in errs:
                c = out[e[key] or "not recorded"]["categories"]
                c[e["category"]] = c.get(e["category"], 0) + 1
            return out

        recent = self.store.q("SELECT e.receipt_id, e.category, e.detail, e.found_by, v.store, v.engine, v.prompt_version "
                              "FROM reading_errors e JOIN reading_reviews v ON v.run_id = e.run_id "
                              "ORDER BY e.id DESC LIMIT 50")
        return {"categories": errors.CATEGORIES, "by_prompt": group("prompt_version"), "by_engine": group("engine"),
                "by_store": group("store"),
                "recent": [dict(e, url=f"/review/{e['receipt_id']}") for e in recent]}

    def _learn_date_order(self, r):
        """An approved receipt shows how its store prints dates: which reading of the printed date is the date
        approved. Only when that is one reading (11/04/26 approved as 2026-11-04 is month first; 04/04/26 says
        nothing)."""
        run = self._primary_run(r)
        parsed = loads(run["parsed_json"], {}) if run else {}
        printed = parsed.get("date_printed") if isinstance(parsed, dict) else None
        options = parsing.date_options(printed)
        orders = [o for o, d in options.items() if o and d == r["purchase_date"]]
        if len(orders) != 1:  # unreadable, written one way only, or the same date both ways (04/04/26)
            return None
        # every spelling of the store learns it: the model reads "MEIJER", "MEIJER #262", ... as separate rows
        names = {norm_store(n) for n in (r["merchant"], r["merchant_raw"]) if n}
        names |= {x["norm_name"] for x in self.store.q("SELECT norm_name FROM stores WHERE name = ?", r["merchant"])}
        changed = [x["norm_name"] for x in self.store.q("SELECT norm_name, date_order FROM stores")
                   if x["norm_name"] in names and x["date_order"] != orders[0]]
        for name in changed:
            self.store.x("UPDATE stores SET date_order = ? WHERE norm_name = ?", orders[0], name)
        if changed:
            log.info("store %s prints dates %s (%r on receipt %s)", r["merchant"], parsing.DATE_ORDERS[orders[0]],
                     printed, r["id"])
            self._date_waiting(r["merchant"])
        return orders[0]

    def _date_waiting(self, merchant):
        """Receipts from a store waiting in review because their date read two ways: now that the store's order is
        known, their date is filled in and their checks run again."""
        known = self.known_stores()
        for w in self.store.q("SELECT * FROM receipts WHERE status = 'parsed' AND purchase_date IS NULL AND merchant = ?",
                              merchant):
            run = self._primary_run(w)
            parsed = loads(run["parsed_json"], {}) if run else {}
            if not isinstance(parsed, dict):
                continue
            d = parsing.to_date(parsed.get("date_printed") or parsed.get("date"), checks.store_date_order(parsed, known)
                                or known.get(norm_store(merchant)))
            if d:
                self.store.x("UPDATE receipts SET purchase_date = ? WHERE id = ?", d, w["id"])
                self._recheck(w["id"])
                log.info("receipt %s: date %s, now that %s's date order is known", w["id"], d, merchant)

    def learn_date_orders(self):
        """Background work: stores with no date order learn it from receipts already approved (by hand or by
        themselves), as an approval would have. -> how many stores learned."""
        rows = self.store.q("SELECT r.* FROM receipts r WHERE r.status = 'approved' AND r.merchant IS NOT NULL AND "
                            "EXISTS (SELECT 1 FROM stores s WHERE s.name = r.merchant AND s.date_order IS NULL) "
                            "ORDER BY r.id DESC")
        learned = set()
        for r in rows:
            if r["merchant"] not in learned and self._learn_date_order(r):
                learned.add(r["merchant"])
        return len(learned)

    def counts(self):
        c = self.store.one(
            "SELECT SUM(status = 'pending') AS pending, SUM(status = 'parsed' AND bucket = 'review') AS review, "
            "SUM(status = 'parsed' AND bucket = 'retake') AS retake, SUM(status = 'approved') AS approved, "
            "SUM(status = 'failed') AS failed FROM receipts")
        c = {k: v or 0 for k, v in c.items()}
        c["unmatched_items"] = self.store.one("SELECT COUNT(*) AS n FROM receipt_items WHERE match IS NULL")["n"]
        c["products"] = self.store.one("SELECT COUNT(*) AS n FROM products")["n"]
        c["products_review"] = self.store.one("SELECT COUNT(*) AS n FROM products WHERE status = 'review'")["n"]
        c["products_pending"] = self.store.one("SELECT COUNT(*) AS n FROM products WHERE status = 'pending'")["n"]
        c["due"] = len(catalog.shopping_list(self.store)["items"])
        receipts, bank, _ = reconcile.report(self.store)
        c["unreconciled_receipts"], c["unreconciled_bank"] = len(receipts), len(bank)
        return c

    # ------------------------------------------------------------ items and products

    def unmatched_items(self, limit=50):
        rows = self.store.q(
            "SELECT i.id, i.receipt_id, i.raw_text, i.line_total, r.merchant, r.purchase_date, i.suggested_product_id, "
            "i.suggested_by, i.suggestion_score, p.name AS s_name, p.brand AS s_brand, p.size AS s_size "
            "FROM receipt_items i JOIN receipts r ON r.id = i.receipt_id LEFT JOIN products p ON p.id = i.suggested_product_id "
            "WHERE i.match IS NULL AND r.status != 'pending' ORDER BY r.purchase_date DESC, i.receipt_id DESC, i.position LIMIT ?", int(limit))
        return [{"id": r["id"], "receipt_id": r["receipt_id"], "raw_text": r["raw_text"], "line_total": r["line_total"],
                 "merchant": r["merchant"], "purchase_date": r["purchase_date"],
                 "suggestion": {"product_id": r["suggested_product_id"],
                                "name": catalog.product_label({"name": r["s_name"], "brand": r["s_brand"], "size": r["s_size"]}),
                                "by": r["suggested_by"], "score": r["suggestion_score"]} if r["suggested_product_id"] else None}
                for r in rows]

    def create_product(self, photos, via="capture", asset_ids=None, name=None):
        pid = self.store.x("INSERT INTO products (name, status, created_at) VALUES (?, ?, ?)", name,
                           "ready" if name else "pending", now())
        try:
            for n, (filename, data) in enumerate(photos, 1):
                self._add_image(data, filename, "products", via, product_id=pid, position=n,
                                asset_id=asset_ids[n - 1] if asset_ids else None)
        except Exception:
            self.store.x("DELETE FROM products WHERE id = ?", pid)
            raise
        self.wake.set()
        return pid

    def parse_pending_products(self, limit=20):
        """Read pending product photos with the product engines, then check them like receipts."""
        pending = self.store.q("SELECT * FROM products WHERE status = 'pending' ORDER BY id LIMIT ?", limit)
        runs, missing = self._read_batch(pending, self.product_photos, "product", self.product_engines)
        for pid, error in missing.items():
            self.store.x("UPDATE products SET status = 'failed', error = ? WHERE id = ?", error, pid)
        for p in pending:
            if p["id"] in runs:
                self._apply_product_runs(p["id"], runs[p["id"]])
        return len(pending)

    def _apply_product_runs(self, pid, runs):
        primary = next(iter(runs.values()))
        if self._server_down(primary):
            log.warning("product %s stays pending, the model server didn't answer: %s", pid, primary["error"])
            return
        self._save_runs(runs, product_id=pid)
        if primary["parsed"] is None:
            self.store.x("UPDATE products SET status = 'failed', error = ? WHERE id = ?", primary["error"] or "no reading", pid)
            return
        others = {name: run["parsed"] for name, run in runs.items() if run["parsed"] is not None}
        a = checks.assess_product(primary["parsed"], others if len(others) > 1 else {})
        rec = a["record"]
        # The barcode itself, when it decodes, beats the digits the model read; either only with a valid check digit.
        code = upc.decode(self.product_photos(pid)) or rec["upc"]
        if code:
            twin = next((p for p in self.store.q("SELECT id, name, upc FROM products WHERE upc IS NOT NULL AND id != ?", pid)
                         if upc.gtin(p["upc"]) == upc.gtin(code)), None)
            if twin:  # the same barcode is the same product: say so, and let a person merge them
                a["checks"].append({"name": "upc", "ok": False,
                                    "detail": f"same UPC as product #{twin['id']} ({twin['name'] or 'no name'}): "
                                              f"merge them on its page if it is the same product"})
                a["bucket"] = "review" if a["bucket"] == "auto" else a["bucket"]
            else:
                a["checks"].append({"name": "upc", "ok": True, "detail": code})
        auto = a["bucket"] == "auto"
        self.store.x("UPDATE products SET name = ?, brand = ?, size = ?, kind = ?, upc = ?, status = ?, bucket = ?, "
                     "engine = ?, checks = ?, confidence = ?, disagreements = ?, error = NULL, approved_at = ? WHERE id = ?",
                     rec["name"], rec["brand"], rec["size"], rec["kind"], code, "ready" if auto else "review", a["bucket"],
                     primary["engine"], json.dumps(a["checks"]), json.dumps(a["confidence"]),
                     json.dumps(a["disagreements"]), now() if auto else None, pid)

    def budget_lines(self):
        """The budget Lines a product can count toward: budget's categories that come with receipts
        (budget.db, read-only). [] when budget.db or its categories table isn't there."""
        import sqlite3
        if not self.budget_db or not Path(self.budget_db).exists():
            return []
        try:
            src = sqlite3.connect(f"file:{self.budget_db}?mode=ro", uri=True, timeout=30)
            try:
                return [r[0] for r in src.execute(
                    "SELECT name FROM categories WHERE receipt = 'expected' ORDER BY name COLLATE NOCASE")]
            finally:
                src.close()
        except sqlite3.Error:
            return []

    def check_budget_line(self, line):
        """-> the Line cleaned up (None for none); ValueError if budget has Lines and this isn't one of them."""
        line = (str(line).strip() or None) if line is not None else None
        if line is not None:
            lines = self.budget_lines()
            if lines and line not in lines:
                raise ValueError(f"{line!r} isn't one of budget's Lines ({', '.join(lines)})")
        return line

    def set_budget_line(self, pid, line):
        """A product's budget Line, or none (its items then stay in the charge's own category)."""
        line = self.check_budget_line(line)
        p = self.store.one("SELECT budget_line FROM products WHERE id = ?", pid)
        if not p:
            raise NotFound(f"no product {pid}")
        if line != p["budget_line"]:
            self.store.x("INSERT INTO corrections (product_id, field, before, after, at) VALUES (?, 'budget_line', ?, ?, ?)",
                         pid, p["budget_line"], line, now())
            self.store.x("UPDATE products SET budget_line = ? WHERE id = ?", line, pid)

    def set_main_photo(self, pid, image_id):
        """The photo that shows the product in the gallery and on the phone: it goes first, the others keep their
        order (and stay: Read again reads them all)."""
        self.product(pid)
        ids = [i["id"] for i in self.store.q("SELECT id FROM images WHERE product_id = ? ORDER BY position, id", pid)]
        if image_id not in ids:
            raise ValueError(f"photo {image_id} isn't one of product {pid}'s")
        with self.store.tx():
            for n, i in enumerate([image_id] + [i for i in ids if i != image_id], 1):
                self.store.x("UPDATE images SET position = ? WHERE id = ?", n, i)
        return self.product(pid)

    def add_product_photos(self, pid, photos, via="capture"):
        """More photos of a product (its tag, its back): added after the others, and the product read again."""
        self.product(pid)
        last = self.store.one("SELECT COALESCE(MAX(position), 0) AS n FROM images WHERE product_id = ?", pid)["n"]
        for n, (filename, data) in enumerate(photos, last + 1):
            self._add_image(data, filename, "products", via, product_id=pid, position=n)
        self.reparse_product(pid)
        return self.store.one("SELECT COUNT(*) AS n FROM images WHERE product_id = ?", pid)["n"]

    def reparse_product(self, pid):
        self.product(pid)
        self.store.x("UPDATE products SET status = 'pending', bucket = NULL, error = NULL, approved_at = NULL WHERE id = ?", pid)
        self.wake.set()

    def product(self, pid):
        p = self.store.one("SELECT * FROM products WHERE id = ?", pid)
        if not p:
            raise NotFound(f"no product {pid}")
        out = catalog.product_summary(self.store, p)
        out["kind"], out["upc"], out["budget_line"] = p["kind"], p["upc"], p["budget_line"]
        out["aliases"] = [a["raw_text"] for a in self.store.q("SELECT raw_text FROM product_aliases WHERE product_id = ?", pid)]
        out["images"] = [{"id": i["id"], "turn": i["turn"], "url": f"/api/images/{i['id']}"} for i in
                         self.store.q("SELECT id, turn FROM images WHERE product_id = ? ORDER BY position, id", pid)]
        out["history"] = catalog.history(self.store, pid)
        out.update({"checks": loads(p["checks"], []), "confidence": loads(p["confidence"], {}),
                    "disagreements": loads(p["disagreements"], {}), "error": p["error"],
                    "runs": self.store.q("SELECT engine, seconds, error FROM engine_runs WHERE product_id = ? "
                                         "ORDER BY id DESC LIMIT 4", pid)})
        return out

    def products(self, q=None, status=None):
        rows = self.store.q("SELECT * FROM products ORDER BY name COLLATE NOCASE")
        if status:
            rows = [p for p in rows if p["status"] == status]
        if q and upc.clean(q):  # a barcode number: the product with that UPC / EAN
            rows = [p for p in rows if p["upc"] and upc.gtin(p["upc"]) == upc.gtin(upc.clean(q))]
        elif q:
            words = q.lower().split()
            rows = [p for p in rows if all(w in catalog.product_label(p).lower() for w in words)]
        return [catalog.product_summary(self.store, p) for p in rows]

    def edit_product(self, pid, data):
        """Hand edits; every change is kept as a correction. approve: accept the product (it needs a name)."""
        p = self.store.one("SELECT * FROM products WHERE id = ?", pid)
        if not p:
            raise NotFound(f"no product {pid}")
        if "budget_line" in data:
            self.check_budget_line(data["budget_line"])  # refuse a bad Line before anything else is saved
        with self.store.tx():
            for f in ("name", "brand", "size", "kind", "upc"):
                if f not in data:
                    continue
                v = str(data[f] or "").strip() or None
                if f == "kind" and v not in (None, *parsing.PRODUCT_KINDS):
                    raise ValueError(f"kind must be one of {', '.join(parsing.PRODUCT_KINDS)}")
                if f == "upc" and v is not None:
                    if not upc.clean(v):
                        raise ValueError(f"{v} isn't a valid UPC or EAN (its check digit is wrong)")
                    v = upc.clean(v)
                if v != p[f]:
                    self.store.x("INSERT INTO corrections (product_id, field, before, after, at) VALUES (?, ?, ?, ?, ?)",
                                 pid, f, p[f], v, now())
                    self.store.x(f"UPDATE products SET {f} = ? WHERE id = ?", v, pid)
            if "budget_line" in data:
                self.set_budget_line(pid, data["budget_line"])
            if data.get("approve"):
                if not self.store.one("SELECT name FROM products WHERE id = ?", pid)["name"]:
                    raise ValueError("a product needs a name before it can be approved")
                self.store.x("UPDATE products SET status = 'ready', approved_at = ? WHERE id = ?", now(), pid)
        return self.product(pid)

    def merge_products(self, pid, into):
        if pid == into:
            raise ValueError("can't merge a product into itself")
        self.product(pid), self.product(into)
        with self.store.tx():
            for table in ("images", "receipt_items", "product_aliases"):
                self.store.x(f"UPDATE {table} SET product_id = ? WHERE product_id = ?", into, pid)
            self.store.x("UPDATE receipt_items SET suggested_product_id = ? WHERE suggested_product_id = ?", into, pid)
            self.store.x("UPDATE products SET upc = (SELECT upc FROM products WHERE id = ?) WHERE id = ? AND upc IS NULL",
                         pid, into)
            self.store.x("DELETE FROM products WHERE id = ?", pid)
        return self.product(into)

    # ------------------------------------------------------------ watching Immich

    def poll_albums(self):
        """New photos put straight into the Immich albums: each Receipts photo is one receipt (merge on the
        review page if a receipt was photographed in parts); each Products photo one product."""
        n = 0
        for album in ("receipts", "products"):
            assets = self.photos.album_assets(ALBUMS[album])
            known = {r["immich_asset_id"] for r in self.store.q("SELECT immich_asset_id FROM images")}
            for a in sorted((a for a in assets if a["id"] not in known), key=lambda a: a.get("fileCreatedAt") or ""):
                name = a.get("originalFileName") or a["id"]
                via = "syncthing" if a["id"] in set(self.store.get("syncthing_assets", [])) else "immich"
                if album == "receipts":
                    self.create_receipt([(name, None)], via=via, asset_ids=[a["id"]])
                else:
                    self.create_product([(name, None)], via=via, asset_ids=[a["id"]])
                n += 1
        return n

    def sync_library(self):
        """Syncthing: the phone folder is an Immich external library (IMMICH_LIBRARY_ID). Photos under a
        Receipts/ or Products/ folder in it are added to that album; poll_albums then picks them up."""
        if not self.library_id:
            return 0
        seen = set(self.store.get("syncthing_assets", []))
        add = {"receipts": [], "products": []}
        for a in self.photos.library_assets(self.library_id):
            if a["id"] in seen:
                continue
            parts = [p.lower() for p in re.split(r"[\\/]", a.get("originalPath") or "")]
            for album in add:
                if ALBUMS[album].lower() in parts[:-1]:
                    add[album].append(a["id"])
        for album, ids in add.items():
            self.photos.add_to_album(ALBUMS[album], ids)
            seen.update(ids)
        self.store.put("syncthing_assets", sorted(seen))
        return sum(len(v) for v in add.values())

    def work_once(self):
        """One round of background work. Returns what it did."""
        done = {}
        with self.work_lock:
            for name, fn in (("library", self.sync_library), ("albums", self.poll_albums),
                             ("receipts", self.parse_pending), ("products", self.parse_pending_products),
                             ("item suggestions", self.suggest_items), ("notes", self.read_notes),
                             ("photo checksums", self.hash_photos),
                             ("page copies", self.make_page_copies), ("error log", self.log_reviewed_errors),
                             ("date orders", self.learn_date_orders), ("store non-items", self.learn_store_nonitems)):
                try:
                    done[name] = fn()
                except Exception as e:  # noqa: BLE001 - keep the worker alive; log and go on
                    log.warning("%s: %s", name, e)
                    done[name] = f"error: {e}"
        return done

    def suggest_items(self):
        return catalog.suggest_with_model(self.store, self.text_engine)

    def read_notes(self):
        return self.notes.read_pending() if self.notes else 0

    def require_notes(self):
        if self.notes is None:
            raise ValueError("notes aren't set up: NOTES_DATABASE_URL isn't set (README, Handwritten notes)")
        return self.notes

    def run_worker(self, interval=60, stop=None):
        stop = stop or threading.Event()
        while not stop.is_set():
            result = self.work_once()
            if any(v for v in result.values()):
                log.info("work: %s", result)
            self.wake.wait(interval)
            self.wake.clear()

    # ------------------------------------------------------------ labeled set for the bake-off

    def export_labels(self, set_dir):
        """Approved receipts and products -> bake-off test-set folders (photos + label.json), so corrections grow
        it. Receipts go to sNNNN folders, products to psNNNN (the bake-off reads a p... folder as a product)."""
        set_dir = Path(set_dir)
        cents = lambda v: None if v is None else f"{v / 100:.2f}"  # noqa: E731
        n = 0
        for r in self.store.q("SELECT * FROM receipts WHERE status = 'approved'"):
            items = self.store.q("SELECT raw_text, quantity, line_total FROM receipt_items WHERE receipt_id = ? ORDER BY position", r["id"])
            label = {"store": [r["merchant"]] + ([r["merchant_raw"]] if r["merchant_raw"] and r["merchant_raw"] != r["merchant"] else []),
                     "date": r["purchase_date"], "tax": cents(r["tax"]), "total": cents(r["total"]),
                     "items": [{"name": i["raw_text"], "quantity": i["quantity"], "price": cents(i["line_total"])} for i in items]}
            n += self._export(set_dir / f"s{r['id']:04d}", self.receipt_photos(r["id"]), label, r["bucket"] != "auto")
        for p in self.store.q("SELECT * FROM products WHERE status = 'ready' AND approved_at IS NOT NULL"):
            photos = self.product_photos(p["id"])
            if photos:
                n += self._export(set_dir / f"ps{p['id']:04d}", photos,
                                  {"name": p["name"], "brand": p["brand"], "size": p["size"]}, p["bucket"] != "auto")
        return n

    @staticmethod
    def _export(dest, photos, label, reviewed):
        if dest.exists():
            return 0
        dest.mkdir(parents=True)
        for n_photo, path in enumerate(photos, 1):
            shutil.copy2(path, dest / f"{n_photo}{path.suffix}")
        (dest / "label.json").write_text(json.dumps(label, indent=2) + "\n")
        if reviewed:
            (dest / "tags.txt").write_text("reviewed\n")
        return 1

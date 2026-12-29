import json
import os
import sqlite3
import threading
import urllib.error
import urllib.request
from datetime import date, timedelta
from http.server import ThreadingHTTPServer

import pytest

from fakes import RECEIPT, FakeGoogle, FakeImmich, FakeModel, png

import bakeoff
import catalog
import checks
import immich
import reconcile
import web
from picker import Picker
from service import Service

TODAY = date(2026, 10, 31)


@pytest.fixture
def model():
    m = FakeModel()
    yield m
    m.close()


@pytest.fixture
def immich_fake():
    f = FakeImmich()
    yield f
    f.close()


def make_service(tmp_path, model, engines=("vl-a",), photos=None, **env):
    eng = tmp_path / "engines.json"
    eng.write_text(json.dumps({"engines": [
        {"name": "vl-a", "kind": "vlm", "url": model.url, "model": "a"},
        {"name": "vl-b", "kind": "vlm", "url": model.url, "model": "b"},
    ]}))
    env = {"PHOTO_OCR_RECEIPT_ENGINE": ",".join(engines), "LLM_URL": model.url, "LLM_MODEL": "text", **env}
    return Service(tmp_path / "home", engines_path=eng, photos=photos, env=env)


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    class D(date):
        @classmethod
        def today(cls):
            return TODAY
    monkeypatch.setattr(checks, "date", D)
    monkeypatch.setattr(catalog, "date", D)
    monkeypatch.setattr(reconcile, "date", D)


# ------------------------------------------------------------ checks and buckets

def test_buckets():
    known = {"gianteagle"}
    a = checks.assess(RECEIPT, {}, known)
    assert a["bucket"] == "auto" and a["suspect"] == [] and all(c["ok"] for c in a["checks"])

    a = checks.assess(RECEIPT, {}, set())  # a new store
    assert a["bucket"] == "review" and a["suspect"] == ["merchant"]

    bad_sum = dict(RECEIPT, total=7.91)
    a = checks.assess(bad_sum, {}, known)
    assert a["bucket"] == "review" and {"total", "items"} <= set(a["suspect"])
    assert next(c for c in a["checks"] if c["name"] == "sum")["detail"] == "items + tax = 7.19, total = 7.91"

    assert checks.assess(dict(RECEIPT, total=None), {}, known)["bucket"] == "retake"
    assert checks.assess(dict(RECEIPT, date_printed="13/45/2026"), {}, known)["bucket"] == "retake"
    assert checks.assess(dict(RECEIPT, date_printed="2019-01-01"), {}, known)["bucket"] == "review"
    assert checks.assess(dict(RECEIPT, tax="forty"), {}, known)["bucket"] == "review"


def test_disagreement_marks_fields():
    other = dict(RECEIPT, total=7.91)
    a = checks.assess(RECEIPT, {"a": RECEIPT, "b": other}, {"gianteagle"})
    assert a["bucket"] == "review"
    assert a["disagreements"] == {"total": {"a": 719, "b": 791}}
    assert a["confidence"]["total"] == 0.4 and a["suspect"] == ["total"]


def test_ocr_confidence_lowers_a_field():
    lines = [{"text": "TOTAL 7.19", "conf": 0.31}, {"text": "BANANAS 1.29", "conf": 0.95}, None]
    a = checks.assess(RECEIPT, {}, {"gianteagle"}, ocr_lines=lines)
    assert a["confidence"]["total"] == 0.31 and a["bucket"] == "review"


# ------------------------------------------------------------ capture, parse, review

def capture(svc, *shades):
    return svc.create_receipt([(f"IMG_{s}.jpg", png(s)) for s in shades])


def test_capture_parse_review_approve(tmp_path, model):
    svc = make_service(tmp_path, model)
    rid = capture(svc, 1, 2)
    assert svc.receipt(rid)["status"] == "pending"
    assert svc.parse_pending() == 1
    # Both photos went to the model in one request.
    req = json.loads(model.requests[0][2])
    assert sum(1 for c in req["messages"][0]["content"] if c.get("type") == "image_url") == 2

    r = svc.receipt(rid)
    assert (r["status"], r["bucket"], r["suspect"]) == ("parsed", "review", ["merchant"])  # new store
    assert (r["merchant"], r["total"], r["tax"], r["location"]) == ("Giant Eagle", 719, 42, "Mentor, OH")
    assert [i["raw_text"] for i in r["items"]] == ["BANANAS", "MILK 2% GAL", "BREAD WHT", "BONUS SAVINGS"]
    assert r["items"][3]["line_total"] == -100

    items = [{"raw_text": i["raw_text"], "quantity": i["quantity"], "line_total": i["line_total"]} for i in r["items"]]
    items[1]["raw_text"] = "MILK 2% GALLON"
    r = svc.edit(rid, {"merchant": "Giant Eagle #4", "purchase_date": "2026-10-12", "items": items, "approve": True})
    assert r["status"] == "approved"
    fixes = svc.store.q("SELECT field, before, after FROM corrections WHERE receipt_id = ?", rid)
    assert {f["field"] for f in fixes} == {"merchant", "items"}
    assert svc.known_stores() == {"gianteagle4": None, "gianteagle": None}

    # The same store next time (another purchase): everything checks out, so it's saved without review.
    model.receipt = dict(RECEIPT, total=8.19, items=RECEIPT["items"] + [{"name": "GUM", "price": 1.00}])
    rid2 = capture(svc, 3)
    svc.parse_pending()
    r2 = svc.receipt(rid2)
    assert (r2["status"], r2["bucket"], r2["merchant"]) == ("approved", "auto", "Giant Eagle #4")


def test_two_engines_disagree(tmp_path, model):
    model.by_model["b"] = dict(RECEIPT, total=7.91)
    svc = make_service(tmp_path, model, engines=("vl-a", "vl-b"))
    rid = capture(svc, 1)
    svc.parse_pending()
    r = svc.receipt(rid)
    assert r["bucket"] == "review" and "total" in r["suspect"]
    assert r["disagreements"]["total"] == {"vl-a": 719, "vl-b": 791}
    assert r["total"] == 719  # the first engine's reading is used
    assert {x["engine"] for x in r["runs"]} == {"vl-a", "vl-b"}


def test_retake_and_failure(tmp_path, model):
    model.receipt = dict(RECEIPT, total=None)
    svc = make_service(tmp_path, model)
    rid = capture(svc, 1)
    svc.parse_pending()
    assert svc.receipt(rid)["bucket"] == "retake"
    assert svc.counts()["retake"] == 1

    model.fail = True
    svc.add_photos(rid, [("again.jpg", png(9))])
    assert svc.receipt(rid)["photos"] == 2
    svc.parse_pending()
    r = svc.receipt(rid)
    assert r["status"] == "failed" and "HTTP 500" in r["error"]


def test_model_server_down_keeps_receipts_pending(tmp_path, model):
    svc = make_service(tmp_path, model)
    rid = capture(svc, 1)
    url = model.url
    model.close()
    svc.parse_pending()
    assert svc.receipt(rid)["status"] == "pending" and svc.store.q("SELECT * FROM engine_runs") == []
    assert url


def test_text_model_defaults_to_the_vision_model(tmp_path, model):
    """LLM_MODEL is the coding model on the workstation; receipt work must not load it."""
    assert make_service(tmp_path, model).text_engine["model"] == "qwen3-vl-8b"
    assert make_service(tmp_path, model, PHOTO_OCR_TEXT_MODEL="other").text_engine["model"] == "other"


def test_merge(tmp_path, model):
    svc = make_service(tmp_path, model)
    a, b = capture(svc, 1), capture(svc, 2)
    svc.parse_pending()
    svc.merge(b, a)
    r = svc.receipt(a)
    assert r["status"] == "pending" and [i["position"] for i in r["images"]] == [1, 2]
    with pytest.raises(Exception):
        svc.receipt(b)


def test_edit_rejects_bad_values(tmp_path, model):
    svc = make_service(tmp_path, model)
    rid = capture(svc, 1)
    with pytest.raises(ValueError):
        svc.edit(rid, {"total": "7.19"})
    with pytest.raises(ValueError):
        svc.edit(rid, {"purchase_date": "10/12/2026"})


# ------------------------------------------------------------ catalog

def approve_receipt(svc, rid):
    svc.edit(rid, {"approve": True})


def test_aliases_products_and_shopping_list(tmp_path, model):
    svc = make_service(tmp_path, model)
    milk = svc.create_product([("milk.jpg", png(50))])
    assert svc.product(milk)["status"] == "pending"
    svc.parse_pending_products()
    p = svc.product(milk)
    assert (p["name"], p["brand"], p["size"], p["status"]) == ("Whole milk", "Great Value", "1 gal", "ready")

    # Three trips a week apart, the last 9 days before "today".
    days = [TODAY - timedelta(days=d) for d in (23, 16, 9)]
    # No alias yet, and the text is too abbreviated for a sure text match: the model is asked to pick.
    model.pick = milk
    rids = []
    for n, d in enumerate(days):
        model.receipt = dict(RECEIPT, date_printed=d.strftime("%b %d, %Y"), items=[{"name": "GV WHL MLK GAL", "price": 3.29 + n * 0.1},
                                                                   {"name": "BAG FEE", "price": 0.10}],
                             tax=0, total=round(3.39 + n * 0.1, 2))
        rids.append(capture(svc, 10 + n))
        svc.parse_pending()
    unmatched = svc.unmatched_items()
    assert len(unmatched) == 6
    assert unmatched[0]["suggestion"]["product_id"] == milk and unmatched[0]["suggestion"]["by"] == "model"

    milk_item = next(i for i in unmatched if i["raw_text"] == "GV WHL MLK GAL")
    assert catalog.confirm_match(svc.store, milk_item["id"], product_id=milk)["matched"] == 3
    bag = next(i for i in unmatched if i["raw_text"] == "BAG FEE")
    assert catalog.confirm_match(svc.store, bag["id"], skip=True)["matched"] == 3
    assert svc.unmatched_items() == []

    for rid in rids:
        approve_receipt(svc, rid)
    p = svc.product(milk)
    assert p["aliases"] == ["GV WHL MLK GAL"] and [h["line_total"] for h in p["history"]] == [349, 339, 329]

    sl = catalog.shopping_list(svc.store)
    assert [(i["name"], i["every_days"], i["overdue_days"], i["usual_store"], i["best_price"]) for i in sl["items"]] == \
        [("Whole milk", 7, 2, "Giant Eagle", 329)]

    # The alias matches by itself next time.
    model.receipt = dict(RECEIPT, items=[{"name": "GV WHL MLK GAL", "price": 3.29}], tax=0, total=3.29)
    rid = capture(svc, 30)
    svc.parse_pending()
    assert svc.receipt(rid)["items"][0]["match"] == "alias"


def test_product_buckets(tmp_path, model):
    svc = make_service(tmp_path, model)
    good = svc.create_product([("a.jpg", png(80))])
    svc.parse_pending_products()
    model.product = {"name": "product", "brand": None, "size": "large"}
    vague = svc.create_product([("b.jpg", png(81))])
    svc.parse_pending_products()
    model.product = {"name": None, "brand": None, "size": None}
    blurry = svc.create_product([("c.jpg", png(82))])
    svc.parse_pending_products()

    p = svc.product(good)
    assert (p["status"], p["bucket"], p["suspect"]) == ("ready", "auto", [])
    p = svc.product(vague)
    assert (p["status"], p["bucket"], p["suspect"]) == ("review", "review", ["name", "size"])
    assert [c["ok"] for c in p["checks"]] == [False, False]
    assert svc.product(blurry)["bucket"] == "retake"
    assert {x["id"] for x in svc.products(status="review")} == {vague, blurry}
    assert svc.counts()["products_review"] == 2

    # Fixing and approving a product keeps the changes as corrections.
    with pytest.raises(ValueError):
        svc.edit_product(blurry, {"approve": True})
    p = svc.edit_product(vague, {"name": "Dish soap", "size": "24 fl oz", "approve": True})
    assert (p["status"], p["name"], p["size"]) == ("ready", "Dish soap", "24 fl oz")
    assert {c["field"] for c in svc.store.q("SELECT field FROM corrections WHERE product_id = ?", vague)} == {"name", "size"}

    svc.reparse_product(vague)
    assert svc.product(vague)["status"] == "pending"


def test_two_engines_disagree_on_a_product(tmp_path, model):
    model.product_by_model["b"] = {"name": "2% milk", "brand": "Great Value", "size": "half gal"}
    svc = make_service(tmp_path, model, engines=("vl-a", "vl-b"))
    assert [e["name"] for e in svc.product_engines] == ["vl-a", "vl-b"]
    pid = svc.create_product([("m.jpg", png(83))])
    svc.parse_pending_products()
    p = svc.product(pid)
    assert p["status"] == "review" and set(p["disagreements"]) == {"name", "size"}
    assert p["name"] == "Whole milk" and {r["engine"] for r in p["runs"]} == {"vl-a", "vl-b"}


def test_product_engines_can_differ_from_receipt_engines(tmp_path, model):
    svc = make_service(tmp_path, model, PHOTO_OCR_PRODUCT_ENGINE="vl-b")
    assert [e["name"] for e in svc.parse_engines] == ["vl-a"] and [e["name"] for e in svc.product_engines] == ["vl-b"]
    with pytest.raises(ValueError):
        make_service(tmp_path, model, PHOTO_OCR_PRODUCT_ENGINE="nope")


def test_text_suggestion_and_product_merge(tmp_path, model):
    svc = make_service(tmp_path, model)
    bananas = svc.create_product([("b.jpg", png(60))], name="Bananas")
    dup = svc.create_product([("b2.jpg", png(61))], name="Banana bunch")
    model.receipt = dict(RECEIPT, items=[{"name": "BANANAS", "price": 1.29}], tax=0, total=1.29)
    capture(svc, 1)
    svc.parse_pending()
    s = svc.unmatched_items()[0]["suggestion"]
    assert s["product_id"] == bananas and s["by"] == "text" and s["score"] == 1.0
    merged = svc.merge_products(dup, bananas)
    assert len(merged["images"]) == 2


# ------------------------------------------------------------ Immich

def test_immich_upload_poll_and_syncthing(tmp_path, model, immich_fake):
    client = immich.Immich(immich_fake.url, "k1")
    svc = make_service(tmp_path, model, photos=client, IMMICH_LIBRARY_ID="lib1")
    rid = capture(svc, 1, 2)
    album = next(a for a in immich_fake.albums.values() if a["albumName"] == "Receipts")
    assert len(album["assets"]) == 2 and immich_fake.key_seen == {"k1"}

    # A photo put straight into the Receipts album, and one synced into the external library.
    immich_fake.add_asset(png(40), "IMG_9.jpg", album="Receipts")
    immich_fake.add_asset(png(41), "IMG_10.jpg", path="/sync/phone/Receipts/IMG_10.jpg", library="lib1")
    immich_fake.add_asset(png(42), "cat.jpg", path="/sync/phone/Camera/cat.jpg", library="lib1")
    immich_fake.add_asset(png(43), "soap.jpg", path="/sync/phone/Products/soap.jpg", library="lib1")
    for p in svc.cache.iterdir():  # photos come back from Immich, not the local copy
        p.unlink()
    done = svc.work_once()
    assert done["library"] == 2 and done["albums"] == 3 and done["receipts"] == 3 and done["products"] == 1
    vias = {r["via"] for r in svc.store.q("SELECT via FROM images WHERE receipt_id IS NOT NULL")}
    assert vias == {"capture", "immich", "syncthing"}
    assert svc.receipt(rid)["status"] == "parsed"
    assert svc.work_once()["albums"] == 0  # nothing new the second time


def test_album_assets_on_immich_v3(immich_fake):
    """Immich v3: GET /albums/{id} has only assetCount; the photos are listed with /search/metadata filtered by
    the album, page by page (size at most 1000)."""
    client = immich.Immich(immich_fake.url, "k1")
    ids = [immich_fake.add_asset(png(i), f"IMG_{i}.jpg", album="Products") for i in range(5)]
    immich_fake.add_asset(png(9), "other.jpg", album="Receipts")
    album = client._req("GET", f"/albums/{client.album_id('Products')}")
    assert "assets" not in album and album["assetCount"] == 5  # the v3 shape that broke the old code

    assert [a["id"] for a in client.album_assets("Products", page_size=2)] == ids  # three pages of 2, 2, 1
    assert [q["page"] for q in immich_fake.searches] == [1, 2, 3]
    assert all(q["albumIds"] == [client.album_id("Products")] and q["size"] == 2 for q in immich_fake.searches)
    assert client.album_assets("Empty") == []

    immich_fake.searches.clear()
    client.album_assets("Products")
    assert immich_fake.searches[0]["size"] == 1000  # the default page, Immich's maximum


def test_upload_without_device_fields(tmp_path):
    """Newer Immich servers refuse the device fields; the upload is sent again without them."""
    calls = []

    def handle(method, path, query, headers, body):
        calls.append(body)
        if b"deviceAssetId" in body:
            return 400, {"message": ["property deviceAssetId should not exist"]}, None
        return 201, {"id": "a1", "status": "created"}, None

    from fakes import Server
    srv = Server(handle)
    try:
        assert immich.Immich(srv.url, "k").upload(png(), "x.jpg") == "a1"
        assert len(calls) == 2
    finally:
        srv.close()


# ------------------------------------------------------------ HTTP API and pages

@pytest.fixture
def api(tmp_path, model):
    svc = make_service(tmp_path, model)
    google = FakeGoogle([("g1.png", png(70)), ("g2.png", png(71))])
    pk = Picker(svc.store, "cid", "secret", "https://ws.example.ts.net", api=google.url + "/v1", token_url=google.url + "/token")
    app = web.App(svc, pk)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"

    def call(method, path, body=None, ctype=None):
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        req = urllib.request.Request(base + path, data, method=method,
                                     headers={"Content-Type": ctype or "application/json"} if data is not None else {})
        try:
            with urllib.request.urlopen(req) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if resp.headers["Content-Type"] == "application/json" else raw)
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    call.svc, call.google, call.app, call.base = svc, google, app, base
    yield call
    httpd.shutdown()
    google.close()


def form(files, **fields):
    from immich import multipart
    return multipart(fields, [(name, fn, data, "image/png") for name, fn, data in files])


def test_api_receipt_flow(api):
    body, ctype = form([("photo", "a.png", png(1)), ("photo", "b.png", png(2))], note="lunch")
    status, r = api("POST", "/api/receipts", body, ctype)
    assert status == 201 and r == {"id": 1, "photos": 2, "status": "pending"}
    api.svc.parse_pending()
    status, r = api("GET", "/api/receipts?status=parsed")
    assert [x["id"] for x in r["receipts"]] == [1] and r["receipts"][0]["url"] == "/review/1"
    status, full = api("GET", "/api/receipts/1")
    assert full["note"] == "lunch" and len(full["images"]) == 2
    status, img = api("GET", full["images"][1]["url"])
    assert img == png(2)
    status, r = api("POST", "/api/receipts/1", {"total": 720, "approve": True})
    assert r["status"] == "approved" and r["total"] == 720
    status, s = api("GET", "/api/summary")
    assert s["approved"] == 1 and s["review"] == 0
    assert api("GET", "/api/health")[1] == {"ok": True, "immich": None, "engines": ["vl-a"], "product_engines": ["vl-a"],
                                                 "notes": None, "version": 1}


def test_api_errors(api):
    assert api("GET", "/api/receipts/99") == (404, {"error": "no receipt 99"})
    assert api("POST", "/api/receipts", b"{}")[0] == 400
    body, ctype = form([("photo", "notes.txt", b"hi")])
    assert api("POST", "/api/receipts", body, ctype) == (400, {"error": "notes.txt: not a photo (JPEG, PNG, WebP or HEIC)"})
    assert api("DELETE", "/api/summary")[0] == 405
    assert api("GET", "/nope")[0] == 404
    assert api("POST", "/api/items/5/match", {})[0] == 400


def test_pages_render(api):
    api.svc.create_receipt([("a.png", png(1))])
    api.svc.create_product([("p.png", png(2))], name="Soap")
    for path in ["/", "/capture", "/review", "/review/1", "/items", "/products", "/products/1", "/shopping", "/reconcile",
                 "/picker", "/manifest.webmanifest", "/sw.js", "/icon.svg"]:
        status, body = api("GET", path)
        assert status == 200, path
    assert b"Add another photo" in api("GET", "/capture")[1]


def test_api_products_and_items(api, model):
    body, ctype = form([("photo", "milk.png", png(5))])
    assert api("POST", "/api/products", body, ctype) == (201, {"id": 1, "status": "pending"})
    api.svc.parse_pending_products()
    api.svc.create_receipt([("r.png", png(6))])
    api.svc.parse_pending()
    items = api("GET", "/api/items/unmatched")[1]["items"]
    status, res = api("POST", f"/api/items/{items[0]['id']}/match", {"new_product": {"name": "Bananas"}})
    assert status == 200 and res["matched"] == 1
    assert {p["name"] for p in api("GET", "/api/products")[1]["products"]} == {"Whole milk", "Bananas"}
    assert api("GET", "/api/products?q=milk")[1]["products"][0]["brand"] == "Great Value"
    assert api("POST", "/api/products/1", {"size": "half gal"})[1]["size"] == "half gal"
    assert api("GET", "/api/shopping-list")[1]["items"] == []


def test_google_photos_picker(api):
    assert api("GET", "/api/picker/status")[1] == {"configured": True, "signed_in": False, "auth_url": "/picker/auth"}
    assert api("POST", "/api/picker/sessions", {"album": "receipts"})[0] == 400  # not signed in
    pk = api.app.picker
    url = pk.auth_url()
    assert "photospicker.mediaitems.readonly" in url and "access_type=offline" in url
    state = api.svc.store.get("google_oauth_state")
    with pytest.raises(Exception):
        pk.finish_auth("the-code", "forged")
    pk.finish_auth("the-code", state)
    assert pk.signed_in

    status, s = api("POST", "/api/picker/sessions", {"album": "receipts"})
    assert status == 200 and s["picker_uri"].startswith("https://photos.google.com/")
    api.app.picker_threads[s["id"]].join(10)
    assert api("GET", f"/api/picker/sessions/{s['id']}")[1] == {"state": "done", "imported": 2, "error": None}
    assert [r["via"] for r in api.svc.store.q("SELECT via FROM images")] == ["picker", "picker"]
    assert api.svc.counts()["pending"] == 2 and api.google.deleted == ["sess1"]


# ------------------------------------------------------------ reconciliation

def make_budget_db(path, rows):
    """A store laid out like budget.db's transactions table."""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE IF NOT EXISTS transactions (account TEXT, date TEXT, description TEXT, amount INTEGER, balance INTEGER)")
    con.executemany("INSERT INTO transactions VALUES (?, ?, ?, ?, ?)", rows)
    con.commit()
    con.close()


def test_reconcile_reads_budget(api, tmp_path):
    assert api("POST", "/api/reconcile/run", {})[0] == 409  # no budget store yet
    api.svc.budget_db = str(tmp_path / "budget.db")
    make_budget_db(api.svc.budget_db, [
        ("checking", "2026-10-13", "GIANT EAGLE #4 10/12 PURCHASE MENTOR OH", -719, 9281),
        ("checking", "2026-10-14", "SUNOCO 0408780500 PURCHASE", -2000, 7281),
        ("checking", "2026-10-16", "INSTACART*ORDER SAN FRANCISCO CA", -5210, 2071)])
    api.svc.create_receipt([("r.png", png(1))])
    api.svc.parse_pending()
    api.svc.edit(1, {"approve": True})

    assert api("POST", "/api/reconcile/run", {})[1] == {"matched": 1, "bank_rows": 3, "bank_new": 3}
    rec = api("GET", "/api/reconcile")[1]
    assert rec["receipts_unmatched"] == []
    assert [b["description"] for b in rec["bank_unmatched"]] == ["INSTACART*ORDER SAN FRANCISCO CA", "SUNOCO 0408780500 PURCHASE"]
    assert api("POST", "/api/reconcile/match", {"receipt_id": 1, "unmatch": True})[1] == {"ok": True}
    assert len(api("GET", "/api/reconcile")[1]["receipts_unmatched"]) == 1

    # New charges in budget are picked up on the next run; ones already copied are not doubled.
    make_budget_db(api.svc.budget_db, [("bills", "2026-10-20", "FIRSTENERGY", -9000, 1000)])
    assert api("POST", "/api/reconcile/run", {})[1] == {"matched": 1, "bank_rows": 4, "bank_new": 1}
    assert api("POST", "/api/bank/import", b"Date,Description,Amount\n", "text/csv")[0] == 404  # budget imports bank files


# ------------------------------------------------------------ the labeled set grows

def test_export_labels_feeds_the_bakeoff(tmp_path, model, capsys):
    svc = make_service(tmp_path, model)
    rid = capture(svc, 1, 2)
    svc.parse_pending()
    svc.edit(rid, {"approve": True})
    pid = svc.create_product([("milk.jpg", png(90))])
    svc.parse_pending_products()  # all checks pass: approved automatically
    set_dir = tmp_path / "bakeoff" / "set"
    assert svc.export_labels(set_dir) == 2 and svc.export_labels(set_dir) == 0
    assert json.loads((set_dir / f"ps{pid:04d}" / "label.json").read_text()) == \
        {"name": "Whole milk", "brand": "Great Value", "size": "1 gal"}
    folder = set_dir / f"s{rid:04d}"
    assert sorted(p.name for p in folder.iterdir()) == ["1.jpg", "2.jpg", "label.json", "tags.txt"]
    assert bakeoff.main(["--home", str(tmp_path / "bakeoff"), "check"]) == 0
    assert bakeoff.score(json.loads((folder / "label.json").read_text()), RECEIPT)["all"]


def test_pages_get_smaller_copies_of_photos(api):
    """A gallery of full-size phone photos loads a row at a time: pages ask for ?w=..., a copy made once and kept."""
    import io
    from PIL import Image
    big = io.BytesIO()
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways, shown upright (as a phone camera saves portrait photos)
    Image.new("RGB", (4000, 3000), (200, 30, 30)).save(big, "JPEG", exif=exif)
    body, ctype = form([("photo", "big.jpg", big.getvalue())])
    api("POST", "/api/products", body, ctype)
    [img] = api.svc.store.q("SELECT id FROM images")

    status, data = api("GET", f"/api/images/{img['id']}?w=400")
    small = Image.open(io.BytesIO(data))
    assert status == 200 and small.size == (400, 533)  # upright: portrait, 400 wide
    assert len(data) < len(big.getvalue()) / 10
    cached = api.svc.cache / "sized" / f"{img['id']}-400.jpg"
    assert cached.exists()
    assert api("GET", f"/api/images/{img['id']}?w=350")[1] == data  # rounds up to the same kept copy
    assert api("GET", f"/api/images/{img['id']}")[1] == big.getvalue()  # no w: the original
    assert api("GET", f"/api/images/{img['id']}?w=big")[0] == 400

    gallery = api("GET", "/products")[1].decode()
    assert '${p.image_url}?w=400' in gallery and 'loading="lazy"' in gallery
    assert '?w=${width || 1200}' in api("GET", "/review/1")[1].decode()


def test_load_times_are_logged_and_summarized(api, caplog):
    import io
    import logging
    from PIL import Image
    big = io.BytesIO()
    Image.new("RGB", (3000, 4000), (10, 120, 200)).save(big, "JPEG")
    body, ctype = form([("photo", "big.jpg", big.getvalue())])
    api("POST", "/api/products", body, ctype)
    [img] = api.svc.store.q("SELECT id FROM images")
    caplog.set_level(logging.INFO, logger="photo-ocr")
    import time as clock

    def logged(text, n):
        """The log lines with ``text``, once there are ``n``: the service logs a request just after sending it,
        so the time to send is counted, which means the next step here can run first."""
        for _ in range(100):
            lines = [r.getMessage() for r in caplog.records if text in r.getMessage()]
            if len(lines) >= n:
                return lines
            clock.sleep(0.02)
        return lines

    api("GET", f"/api/images/{img['id']}?w=400")
    logged(f"/api/images/{img['id']}", 1)
    api("GET", f"/api/images/{img['id']}?w=400")
    lines = logged(f"/api/images/{img['id']}", 2)
    assert len(lines) == 2
    assert lines[0].startswith(f"GET /api/images/{img['id']}?w=400 200 ") and "(shrunk " in lines[0]
    assert lines[1].endswith("(ready-made)")

    status, ok = api("POST", "/api/timings", {"page": "/products", "page_ms": 1840, "items": [
        {"u": "/api/products", "ms": 95, "kb": 3}, {"u": f"/api/images/{img['id']}?w=400", "ms": 2100, "kb": 41},
        {"u": "/api/images/9?w=400", "ms": 300, "kb": 30}]})
    assert status == 200 and ok == {"ok": True}
    phone = [r.getMessage() for r in caplog.records if r.getMessage().startswith("phone ")]
    assert phone == [f"phone /products: page 1.8 s; 2 photos median 1200 ms, slowest 2100 ms "
                     f"(/api/images/{img['id']}?w=400, 41 KB); 1 request, slowest 95 ms (/api/products)"]

    stats = api("GET", "/api/stats")[1]
    assert stats["server"]["photo ?w=400"]["count"] == 2
    assert stats["photo_parts"] == {"shrunk": 1, "ready-made": 1}
    assert stats["phone"]["/products"]["page_load"]["median_ms"] == 1840
    assert stats["phone"]["/products"]["photo"]["max_ms"] == 2100
    assert any("shrunk" in r["parts"] for r in stats["slowest"])
    assert api("GET", "/stats")[0] == 200


def test_photo_fetched_from_immich_is_timed(tmp_path, model, immich_fake):
    import timing
    client = immich.Immich(immich_fake.url, "k1")
    svc = make_service(tmp_path, model, photos=client)
    rid = capture(svc, 1)
    [img] = svc.store.q("SELECT id, cache_path FROM images WHERE receipt_id = ?", rid)
    os.remove(img["cache_path"])
    timing.start()
    svc.image_path(img["id"])
    assert [w for w, _ in timing.parts()] == ["photo from Immich"]


def test_worker_makes_the_page_copies_ahead(tmp_path, model):
    import io
    from PIL import Image
    svc = make_service(tmp_path, model)
    b = io.BytesIO()
    Image.new("RGB", (3000, 4000), (1, 2, 3)).save(b, "JPEG")
    pid = svc.create_product([("p.jpg", b.getvalue())])
    done = svc.work_once()
    [img] = svc.store.q("SELECT id FROM images WHERE product_id = ?", pid)
    assert done["page copies"] == 2
    assert all((svc.cache / "sized" / f"{img['id']}-{w}.jpg").exists() for w in (400, 1200))
    assert svc.work_once()["page copies"] == 0  # made once


def test_readings_keep_their_prompt_and_the_date_as_printed(api, model):
    import parsing
    model.receipt = dict(RECEIPT, date_printed="11/04/26 12:19:13")
    api.svc.create_receipt([("r.png", png(1))])
    api.svc.parse_pending()
    [run] = api("GET", "/api/receipts/1/runs")[1]["runs"]
    assert run["prompt"] == parsing.PROMPT and run["prompt_version"] == parsing.prompt_version(parsing.PROMPT)
    assert (run["date_printed"], run["date"]) == ("11/04/26 12:19:13", None)  # Nov 4 or Apr 11: not known yet
    assert '"date_printed"' in run["raw"]
    assert "date_printed" in run["prompt"] and "YYYY-MM-DD" not in run["prompt"]
    last = api("GET", "/api/receipts/1")[1]["runs"][0]
    assert last["prompt_version"] == run["prompt_version"] and last["created_at"]
    assert api("GET", "/api/receipts/9/runs")[0] == 404


def test_ask_the_model_about_a_receipt(api, model):
    api.svc.create_receipt([("r.png", png(1)), ("s.png", png(2))])
    status, a = api("POST", "/api/receipts/1/ask", {"question": "What date is printed on this receipt?"})
    assert status == 200 and a["answer"] == model.ask_reply and a["engine"] == "vl-a"
    asked = json.loads(model.requests[-1][2])
    content = asked["messages"][0]["content"]
    assert sum(1 for c in content if c.get("type") == "image_url") == 2
    assert content[-1]["text"] == "What date is printed on this receipt?" and "response_format" not in asked
    assert api("POST", "/api/receipts/1/ask", {"question": " "}) == (400, {"error": "type a question"})


def test_an_existing_store_gets_the_new_columns(tmp_path):
    import db
    old = tmp_path / "old.db"
    con = sqlite3.connect(old)
    con.execute("CREATE TABLE engine_runs (id INTEGER PRIMARY KEY, receipt_id INTEGER, product_id INTEGER, engine TEXT "
                "NOT NULL, raw_output TEXT, parsed_json TEXT, ocr_json TEXT, error TEXT, seconds REAL, created_at TEXT NOT NULL)")
    con.execute("INSERT INTO engine_runs (engine, created_at) VALUES ('qwen3-vl-8b', '2026-11-06T10:00:00')")
    con.commit()
    con.close()
    store = db.Store(old)
    [row] = store.q("SELECT engine, prompt, prompt_version FROM engine_runs")
    assert row == {"engine": "qwen3-vl-8b", "prompt": None, "prompt_version": None}
    db.Store(old)  # opening again changes nothing


@pytest.mark.parametrize("printed, options", [
    ("11/04/26", {"mdy": "2026-11-04", "dmy": "2026-04-11"}),
    ("1/4/26", {"mdy": "2026-01-04", "dmy": "2026-04-01"}),
    ("11/04/26 12:19:13", {"mdy": "2026-11-04", "dmy": "2026-04-11"}),
    ("TC# 1234 11.04.2026 12:19", {"mdy": "2026-11-04", "dmy": "2026-04-11"}),
    ("04/04/26", {"mdy": "2026-04-04", "dmy": "2026-04-04"}),
    ("11/25/2026", {"mdy": "2026-11-25"}), ("25/11/26", {"dmy": "2026-11-25"}), ("25-11-2026", {"dmy": "2026-11-25"}),
    ("2026-11-04", {"": "2026-11-04"}), ("2026/11/04 08:15", {"": "2026-11-04"}),
    ("Nov 4, 2026", {"": "2026-11-04"}), ("4 November 2026", {"": "2026-11-04"}), ("SAT NOV 04 26", {"": "2026-11-04"}),
    ("13/45/26", {}), ("", {}), (None, {}), ("soon", {})])
def test_every_way_a_printed_date_reads(printed, options):
    import parsing
    assert parsing.date_options(printed) == options


def test_to_date_converts_only_what_reads_one_way():
    import parsing
    assert parsing.to_date("25/11/26") == "2026-11-25" and parsing.to_date("04/04/26") == "2026-04-04"
    assert parsing.to_date("11/04/26") is None
    assert parsing.to_date("11/04/26", "mdy") == "2026-11-04" and parsing.to_date("11/04/26", "dmy") == "2026-04-11"


def test_a_store_learns_its_date_order_from_the_first_approved_receipt(api, model):
    model.receipt = dict(RECEIPT, store="Walmart", date_printed="10/04/26 12:19:13")
    api.svc.create_receipt([("r.png", png(1))])
    api.svc.parse_pending()
    r = api("GET", "/api/receipts/1")[1]
    assert (r["bucket"], r["purchase_date"]) == ("review", None)  # not a retake: the date is readable, two ways
    [date_check] = [c for c in r["checks"] if c["name"] == "date"]
    assert not date_check["ok"] and "this store's date order isn't known yet" in date_check["detail"]
    assert date_check["choices"] == [{"order": "mdy", "date": "2026-10-04", "label": "month first"},
                                     {"order": "dmy", "date": "2026-04-10", "label": "day first"}]
    api("POST", "/api/receipts/1", {"purchase_date": "2026-10-04", "approve": True})
    assert api.svc.known_stores()["walmart"] == "mdy"

    model.receipt = dict(RECEIPT, store="WALMART", date_printed="10/05/26 09:02")
    api.svc.create_receipt([("s.png", png(2))])
    api.svc.parse_pending()
    r = api("GET", "/api/receipts/2")[1]
    assert r["purchase_date"] == "2026-10-05" and r["bucket"] == "auto"
    assert api("GET", "/api/receipts/2/runs")[1]["runs"][0]["date"] == "2026-10-05"


def test_a_date_that_reads_one_way_teaches_the_order_too(api, model):
    model.receipt = dict(RECEIPT, store="Tim Hortons", date_printed="25/10/26")  # only day first is a real date
    api.svc.create_receipt([("r.png", png(1))])
    api.svc.parse_pending()
    assert api("GET", "/api/receipts/1")[1]["purchase_date"] == "2026-10-25"
    api("POST", "/api/receipts/1", {"approve": True})
    assert api.svc.known_stores()["timhortons"] == "dmy"
    model.receipt = dict(RECEIPT, store="Tim Hortons", date_printed="04/10/26")
    api.svc.create_receipt([("s.png", png(2))])
    api.svc.parse_pending()
    assert api("GET", "/api/receipts/2")[1]["purchase_date"] == "2026-10-04"


def test_the_same_date_both_ways_teaches_nothing(api, model):
    model.receipt = dict(RECEIPT, store="Walmart", date_printed="10/10/26")
    api.svc.create_receipt([("r.png", png(1))])
    api.svc.parse_pending()
    api("POST", "/api/receipts/1", {"approve": True})
    assert api.svc.known_stores()["walmart"] is None


def test_review_page_offers_the_two_readings(api):
    page = api("GET", "/review/1")[1].decode()
    assert "c.choices" in page and "datepick" in page and "f_purchase_date" in page


TRUTH = {"store": "Meijer", "date": "2026-10-04", "tax": 42, "total": 619,
         "items": [{"name": "BANANAS", "quantity": 1, "price": 129}, {"name": "MILK 2% GAL", "quantity": 1, "price": 399},
                   {"name": "BREAD WHT", "quantity": 1, "price": 249}, {"name": "MPERKS COUPON", "quantity": None, "price": -200}]}


def reading(**changes):
    r = {"store": "Meijer", "date_printed": "10/04/26", "tax": 0.42, "total": 6.19,
         "items": [{"name": "BANANAS", "price": 1.29}, {"name": "MILK 2% GAL", "price": 3.99},
                   {"name": "BREAD WHT", "price": 2.49}, {"name": "MPERKS COUPON", "price": -2.00}]}
    r.update(changes)
    return r


def plain(found):
    return [{k: e[k] for k in ("category", "detail")} for e in found]


def cats(found):
    return [e["category"] for e in found]


def test_a_right_reading_has_no_errors():
    import errors
    assert errors.classify(reading(), TRUTH, "mdy") == []


def test_a_summary_line_read_as_an_item():
    import errors
    savings = reading(items=reading()["items"] + [{"name": "SAVINGS TOTAL", "price": -2.00}])
    assert plain(errors.classify(savings, TRUTH, "mdy")) == [{"category": "summary_line", "detail": "'SAVINGS TOTAL' -2.00"}]
    subtotal = reading(items=reading()["items"] + [{"name": "SUBTTL", "price": 5.77}])  # its amount says so
    assert cats(errors.classify(subtotal, TRUTH, "mdy")) == ["summary_line"]
    unnamed = reading(items=reading()["items"] + [{"name": "MPERKS", "price": -2.00}])  # the discounts' total
    assert cats(errors.classify(unnamed, TRUTH, "mdy")) == ["summary_line"]
    # its text alone says so too, even when another mistake keeps the sum from working out
    worse = reading(total=9.99, items=reading()["items"] + [{"name": "YOU SAVED", "price": -2.00}])
    assert cats(errors.classify(worse, TRUTH, "mdy")) == ["summary_line", "misread_total"]


def test_line_errors_by_category():
    import errors
    items = reading()["items"]
    twice = reading(items=items + [items[0]], total=7.48)
    assert cats(errors.classify(twice, TRUTH, "mdy")) == ["duplicate_line", "misread_total"]
    extra = reading(items=items + [{"name": "GUM", "price": 1.00}], total=7.19)  # its own sum balances with it
    assert cats(errors.classify(extra, TRUTH, "mdy")) == ["extra_line", "misread_total"]
    extra = reading(items=items + [{"name": "GUM", "price": 1.00}])
    assert plain(errors.classify(extra, TRUTH, "mdy")) == [{"category": "extra_line", "detail": "'GUM' 1.00"}]
    missed = reading(items=items[:3])
    assert cats(errors.classify(missed, TRUTH, "mdy")) == ["missed_line"]
    price = reading(items=[{"name": "BANANAS", "price": 1.92}] + items[1:])
    assert plain(errors.classify(price, TRUTH, "mdy")) == [{"category": "misread_price", "detail": "BANANAS: read 1.92, is 1.29"}]
    text = reading(items=[{"name": "BANAMAS", "price": 1.29}] + items[1:])
    assert cats(errors.classify(text, TRUTH, "mdy")) == ["misread_text"]


def test_field_and_date_errors():
    import errors
    assert cats(errors.classify(reading(tax=0.24), TRUTH, "mdy")) == ["misread_tax"]
    assert errors.classify(reading(date_printed="10/07/26"), TRUTH, "mdy")[0]["category"] == "misread_date"
    assert cats(errors.classify(reading(), TRUTH, "dmy")) == ["wrong_date_order"]  # the store's order, not the model
    assert errors.classify(reading(), TRUTH, None) == []  # read two ways and asked: no one's mistake


def test_the_sum_check_offers_to_remove_the_line_that_breaks_it():
    known = {"meijer": "mdy"}
    savings = reading(items=reading()["items"] + [{"name": "SAVINGS TOTAL", "price": -3.00}])
    [s] = [c for c in checks.assess(savings, {}, known)["checks"] if c["name"] == "sum"]
    assert not s["ok"] and s["fix"] == {"remove": [{"name": "SAVINGS TOTAL", "price": -300}]}
    one_coupon = reading(items=reading()["items"] + [{"name": "SAVINGS TOTAL", "price": -2.00}])  # = the coupon
    [s] = [c for c in checks.assess(one_coupon, {}, known)["checks"] if c["name"] == "sum"]
    assert s["fix"]["remove"] == [{"name": "MPERKS COUPON", "price": -200}, {"name": "SAVINGS TOTAL", "price": -200}]
    off = reading(total=9.99)  # no one line explains it
    assert "fix" not in next(c for c in checks.assess(off, {}, known)["checks"] if c["name"] == "sum")


def test_the_savings_printed_against_the_discount_lines():
    known = {"meijer": "mdy"}
    ok = checks.assess(reading(savings=2.00), {}, known)
    assert next(c for c in ok["checks"] if c["name"] == "savings") == {
        "name": "savings", "ok": True, "detail": "discount lines = 2.00, savings printed = 2.00"}
    assert ok["bucket"] == "auto"
    missed = checks.assess(reading(savings=5.00), {}, known)
    assert not next(c for c in missed["checks"] if c["name"] == "savings")["ok"] and missed["bucket"] == "review"
    none = reading(savings=1.50, items=reading()["items"][:3], total=8.19)  # savings inside the prices: no lines
    assert not any(c["name"] == "savings" for c in checks.assess(none, {}, known)["checks"])


def test_the_prompt_says_what_isnt_an_item():
    import parsing
    assert "Summary lines are not items" in parsing.PROMPT and '"savings"' in parsing.PROMPT
    assert "savings" in parsing.SCHEMA["properties"]


def test_errors_are_logged_on_approval_for_every_reading(api, model):
    import parsing
    model.receipt = dict(RECEIPT, items=RECEIPT["items"] + [{"name": "SAVINGS TOTAL", "price": -1.00}])
    api.svc.create_receipt([("r.png", png(1))])
    api.svc.parse_pending()
    r = api("GET", "/api/receipts/1")[1]
    options = next(c for c in r["checks"] if c["name"] == "sum")["fix"]["remove"]
    assert options == [{"name": "BONUS SAVINGS", "price": -100}, {"name": "SAVINGS TOTAL", "price": -100}]
    fix = options[1]
    api.svc.reparse(1)  # read again: the same mistake, a second reading
    api.svc.parse_pending()
    items = [{"raw_text": i["raw_text"], "quantity": i["quantity"], "line_total": i["line_total"]}
             for i in api("GET", "/api/receipts/1")[1]["items"] if i["raw_text"] != "SAVINGS TOTAL"]
    api("POST", "/api/receipts/1", {"items": items, "approve": True, "used_fixes": [fix]})
    rows = api.svc.store.q("SELECT run_id, category, detail, found_by FROM reading_errors ORDER BY run_id")
    assert [(x["category"], x["found_by"]) for x in rows] == [("summary_line", "review"), ("summary_line", "sum check suggestion")]
    report = api("GET", "/api/errors")[1]
    version = parsing.prompt_version(parsing.PROMPT)
    assert report["by_prompt"] == {version: {"readings": 2, "with_errors": 2, "categories": {"summary_line": 2}}}
    assert report["by_store"]["Giant Eagle"]["readings"] == 2
    assert report["recent"][0]["url"] == "/review/1" and report["categories"]["summary_line"]
    assert api.svc.log_reviewed_errors() == 0  # nothing left to compare


def test_receipts_approved_before_the_error_log_are_compared(api, model):
    api.svc.create_receipt([("r.png", png(1))])
    api.svc.create_receipt([("s.png", png(2))])
    api.svc.parse_pending()  # a new store: both in review
    api.svc.store.x("UPDATE receipts SET status = 'approved' WHERE id = 1")  # as if approved before this version
    api.svc.store.x("UPDATE receipts SET status = 'approved', bucket = 'auto' WHERE id = 2")  # nobody checked it
    assert api.svc.log_reviewed_errors() == 1
    assert [x["receipt_id"] for x in api.svc.store.q("SELECT receipt_id FROM reading_reviews")] == [1]
    assert "error log" in api.svc.work_once()


def test_the_prompt_keeps_lines_printed_twice():
    import parsing
    assert "the same text on two lines is two items" in parsing.PROMPT
    assert "a line that appears in two photos is still one line" not in parsing.PROMPT


def test_a_line_printed_twice_and_read_once():
    import errors
    known = {"meijer": "mdy"}
    once = reading(total=7.48)  # BANANAS printed twice (the total counts both), read once
    [s] = [c for c in checks.assess(once, {}, known)["checks"] if c["name"] == "sum"]
    assert not s["ok"] and s["fix"]["add"] == [{"name": "BANANAS", "price": 129}] and "remove" not in s["fix"]
    twice = dict(TRUTH, total=748, items=TRUTH["items"] + [TRUTH["items"][0]])
    assert errors.classify(once, twice, "mdy") == [
        {"category": "repeat_merged", "detail": "'BANANAS' 1.29"}]
    other = dict(TRUTH, total=748, items=TRUTH["items"] + [{"name": "GUM", "quantity": None, "price": 129}])
    assert [e["category"] for e in errors.classify(once, other, "mdy")] == ["missed_line"]


def test_saving_runs_the_checks_again_on_the_receipt_as_edited(api, model):
    short = dict(RECEIPT, total=8.48)  # BANANAS printed twice, read once
    model.receipt = short
    api.svc.create_receipt([("r.png", png(1))])
    api.svc.parse_pending()
    r = api("GET", "/api/receipts/1")[1]
    sum_check = next(c for c in r["checks"] if c["name"] == "sum")
    assert not sum_check["ok"] and sum_check["fix"]["add"] == [{"name": "BANANAS", "price": 129}]
    items = [{"raw_text": i["raw_text"], "quantity": i["quantity"], "line_total": i["line_total"]} for i in r["items"]]
    items.append({"raw_text": "BANANAS", "quantity": 1, "line_total": 129})
    r = api("POST", "/api/receipts/1", {"items": items})[1]
    assert next(c for c in r["checks"] if c["name"] == "sum") == {
        "name": "sum", "ok": True, "detail": "items + tax = 8.48, total = 8.48"}
    assert r["bucket"] == "review" and r["status"] == "parsed"  # how the reading went is kept
    api("POST", "/api/receipts/1", {"approve": True, "used_fixes": [{"name": "BANANAS", "price": 129}]})
    [e] = api.svc.store.q("SELECT category, detail, found_by FROM reading_errors")
    assert e == {"category": "repeat_merged", "detail": "'BANANAS' 1.29", "found_by": "sum check suggestion"}


def picks_asked(model):
    return sum(1 for r in model.requests if "Which of these catalog products" in r[2].decode())


def test_approve_never_waits_on_the_model_and_each_line_is_asked_once(tmp_path, model):
    import timing
    svc = make_service(tmp_path, model)
    milk = svc.create_product([("milk.jpg", png(50))])
    svc.parse_pending_products()
    model.pick = milk
    model.receipt = dict(RECEIPT, items=[{"name": "GV WHL MLK GAL", "price": 3.29}], tax=0, total=3.29)
    rid = capture(svc, 10)
    svc.parse_pending()
    assert picks_asked(model) == 1  # reading the receipt (in the background) asks the model once
    [item] = svc.unmatched_items()
    assert item["suggestion"]["by"] == "model"

    timing.start()
    svc.edit(rid, {"approve": True})
    assert picks_asked(model) == 1  # approving asks nothing: the line was asked about already
    assert {"checks", "error log", "item matches"} <= {w for w, _ in timing.parts()}
    assert svc.unmatched_items()[0]["suggestion"]["by"] == "model"  # and its suggestion is kept

    # An edit that changes the lines: new lines are left to the worker, not asked while you wait.
    svc.edit(rid, {"items": [{"raw_text": "GV 2% MLK GAL", "quantity": 1, "line_total": 329}]})
    assert picks_asked(model) == 1
    assert svc.work_once()["item suggestions"] == 1 and picks_asked(model) == 2
    assert svc.work_once()["item suggestions"] == 0 and picks_asked(model) == 2  # once per line
    assert svc.unmatched_items()[0]["suggestion"] == {"product_id": milk, "name": "Great Value Whole milk 1 gal", "by": "model",
                                                       "score": 0.7}


def test_the_review_page_says_it_is_working(api):
    page = api("GET", "/review/1")[1].decode()
    assert "busy(approve ? '#approve' : '#save', approve ? 'Approving…' : 'Saving…')" in page


def test_a_line_printed_twice_is_said_plainly_everywhere(api, model):
    import parsing
    # 2eca1f64 ("never merge or skip a repeated line") measured worse in the bake-off: 3b79c2c2 is live again
    assert "Never merge or skip a repeated line" not in parsing.PROMPT and parsing.prompt_version(parsing.PROMPT) == "3b79c2c2"
    model.receipt = dict(RECEIPT, total=8.48)  # BANANAS printed twice, read once
    api.svc.create_receipt([("r.png", png(1))])
    api.svc.parse_pending()
    s = next(c for c in api("GET", "/api/receipts/1")[1]["checks"] if c["name"] == "sum")
    # the detail is what TaskDeck's result and the review page show
    assert s["detail"] == ("items + tax = 7.19, total = 8.48; short by exactly the price of BANANAS (1.29): "
                           "printed twice, read once?")
    page = api("GET", "/review/1")[1].decode()
    assert "function twiceAlert()" in page and "A line may be missing:" in page


def test_every_spelling_of_a_store_learns_its_date_order(api, model):
    svc = api.svc
    # Two spellings already known as Walmart (approved before; neither knows its date order)
    svc.store.x("INSERT INTO stores (norm_name, name) VALUES ('walmart', 'Walmart'), ('walmartsupercenter', 'Walmart')")
    model.receipt = dict(RECEIPT, store="WAL-MART #1234", date_printed="10/04/26")
    svc.create_receipt([("r.png", png(1))])
    svc.parse_pending()
    svc.edit(1, {"merchant": "Walmart", "purchase_date": "2026-10-04", "approve": True})
    assert {k: v for k, v in svc.known_stores().items() if k.startswith("wal")} == {
        "walmart": "mdy", "walmartsupercenter": "mdy", "walmart1234": "mdy"}
    model.receipt = dict(RECEIPT, store="Walmart Supercenter", date_printed="10/05/26")  # another spelling
    svc.create_receipt([("s.png", png(2))])
    svc.parse_pending()
    assert svc.receipt(2)["purchase_date"] == "2026-10-05"


def test_receipts_approved_before_teach_their_store_and_waiting_ones_get_their_date(api, model):
    svc = api.svc
    model.receipt = dict(RECEIPT, store="Meijer", date_printed="10/25/26")  # reads one way only: month first
    svc.create_receipt([("a.png", png(1))])
    svc.parse_pending()
    model.receipt = dict(RECEIPT, store="Meijer", date_printed="10/04/26")  # two ways: waits for review
    svc.create_receipt([("b.png", png(2))])
    svc.parse_pending()
    svc.store.x("INSERT INTO stores (norm_name, name) VALUES ('meijer', 'Meijer')")  # as if approved before
    svc.store.x("UPDATE receipts SET status = 'approved', merchant = 'Meijer' WHERE id = 1")
    svc.store.x("UPDATE receipts SET merchant = 'Meijer' WHERE id = 2")
    assert svc.receipt(2)["purchase_date"] is None
    done = svc.work_once()
    assert done["date orders"] == 1
    assert svc.known_stores()["meijer"] == "mdy"
    r = svc.receipt(2)
    assert r["purchase_date"] == "2026-10-04"
    assert next(c for c in r["checks"] if c["name"] == "date")["ok"]
    assert svc.work_once()["date orders"] == 0  # nothing left to learn


# ------------------------------------------------------------ photos: checksums, turning, products' tags and UPC

def jpeg_photo(orientation=1, taken=None, shade=90, size=(40, 20), extra=b""):
    import io
    from PIL import Image
    exif = Image.Exif()
    exif[0x0112] = orientation
    if taken:
        exif[0x0132] = taken
    b = io.BytesIO()
    Image.new("RGB", size, (shade, 30, 200)).save(b, "JPEG", exif=exif)
    return b.getvalue() + extra


def test_the_checksum_ignores_metadata():
    import photohash
    assert photohash.content_hash(photohash.TEST_JPEG) == photohash.TEST_JPEG_HASH  # TaskDeck checks the same
    a = jpeg_photo()
    re_tagged = jpeg_photo(orientation=6, taken="2026:01:02 03:04:05")
    assert a != re_tagged and photohash.content_hash(a) == photohash.content_hash(re_tagged)
    assert photohash.content_hash(a + b"motion photo video") == photohash.content_hash(a)
    assert photohash.content_hash(a) != photohash.content_hash(jpeg_photo(shade=91))
    assert photohash.content_hash(png(1)).startswith("file:")


def test_a_re_tagged_photo_is_refused_before_it_is_uploaded(api, model):
    import photohash
    svc = api.svc
    svc.create_receipt([("a.jpg", jpeg_photo())])
    uploads = len(list((svc.home / "photos").rglob("*.*")))
    with pytest.raises(ValueError, match=r"a2.jpg is already stored \(receipt #1\)"):
        svc.create_product([("a2.jpg", jpeg_photo(orientation=8))])
    assert len(list((svc.home / "photos").rglob("*.*"))) == uploads  # nothing uploaded
    h = photohash.content_hash(jpeg_photo())
    status, r = api("POST", "/api/photos/known", {"hashes": [h, "jpeg:unknown"]})
    assert status == 200 and r == {"known": {h: {"kind": "receipt", "id": 1, "url": "/review/1"}}}


def test_photos_stored_before_get_their_checksum(api, model):
    import photohash
    svc = api.svc
    svc.create_receipt([("a.jpg", jpeg_photo())])
    svc.store.x("UPDATE images SET content_hash = NULL")
    assert svc.work_once()["photo checksums"] == 1
    assert svc.store.one("SELECT content_hash FROM images")["content_hash"] == photohash.content_hash(jpeg_photo())


def test_turning_a_photo_for_pages_and_readings(api, model):
    from PIL import Image
    import io
    svc = api.svc
    svc.create_receipt([("a.jpg", jpeg_photo(size=(40, 20)))])
    before = svc.store.one("SELECT content_hash, cache_path FROM images")
    assert api("POST", "/api/images/1", {"turn": 90})[1] == {"id": 1, "turn": 90, "receipt_id": 1, "product_id": None}
    raw = api("GET", "/api/images/1?w=400")[1]
    assert Image.open(io.BytesIO(raw)).size == (20, 40)
    assert Image.open(svc.receipt_photos(1)[0]).size == (20, 40)  # the model gets it upright too
    after = svc.store.one("SELECT content_hash, cache_path FROM images")
    assert after == before and Image.open(after["cache_path"]).size == (40, 20)  # the photo itself is unchanged
    assert api("GET", "/api/receipts/1")[1]["images"][0]["turn"] == 90
    assert api("POST", "/api/images/1", {"turn": 45})[1] == {"error": "turn must be 0, 90, 180 or 270"}


def test_a_tag_photo_added_to_a_product_reads_it_again(api, model):
    svc = api.svc
    pid = svc.create_product([("front.jpg", jpeg_photo(shade=10))])
    svc.parse_pending_products()
    body, ctype = form([("photo", "tag.jpg", jpeg_photo(shade=20))])
    assert api("POST", f"/api/products/{pid}/photos", body, ctype)[1] == {"id": pid, "photos": 2, "status": "pending"}
    svc.parse_pending_products()
    request = json.loads(model.requests[-1][2])
    assert sum(c["type"] == "image_url" for c in request["messages"][0]["content"]) == 2
    assert "its tag (a clothing" in request["messages"][0]["content"][-1]["text"]


def test_clothing_sizes_and_the_upc(api, model):
    svc = api.svc
    model.product = {"kind": "clothing", "name": "Jeans", "brand": "Levi's", "size": "34W 32L", "upc": "036000291452"}
    jeans = svc.create_product([("tag.jpg", jpeg_photo(shade=110))])
    svc.parse_pending_products()
    p = svc.product(jeans)
    assert (p["kind"], p["size"], p["upc"], p["status"]) == ("clothing", "34W 32L", "036000291452", "ready")

    model.product = {"kind": "packaged", "name": "Jeans", "brand": "Levi's", "size": "XL", "upc": "036000291453"}
    other = svc.create_product([("tag2.jpg", jpeg_photo(shade=150))])
    svc.parse_pending_products()
    p = svc.product(other)
    assert p["upc"] is None  # a wrong check digit: dropped, not stored
    assert p["status"] == "review" and any(c["name"] == "size" and not c["ok"] for c in p["checks"])  # packaged: unit

    model.product = {"kind": "clothing", "name": "Jeans", "brand": "Levi's", "size": "34W 32L", "upc": "0036000291452"}
    twin = svc.create_product([("tag3.jpg", jpeg_photo(shade=190))])
    svc.parse_pending_products()
    p = svc.product(twin)
    upc_check = next(c for c in p["checks"] if c["name"] == "upc")
    assert not upc_check["ok"] and f"same UPC as product #{jeans}" in upc_check["detail"] and p["status"] == "review"

    status, err = api("POST", f"/api/products/{other}", {"upc": "036000291453"})
    assert status == 400 and "check digit" in err["error"]
    assert api("POST", f"/api/products/{other}", {"upc": "4006381333931", "kind": "other"})[1]["upc"] == "4006381333931"
    svc.merge_products(other, twin)
    assert svc.product(twin)["upc"] == "0036000291452"  # the product kept keeps its own


def test_a_barcode_that_decodes_beats_the_digits_read(api, model, monkeypatch):
    import upc
    monkeypatch.setattr(upc, "decode", lambda paths: "4006381333931")
    model.product = {"kind": "packaged", "name": "Pencils", "brand": "Faber", "size": "12 ct", "upc": "036000291452"}
    pid = api.svc.create_product([("p.jpg", jpeg_photo(shade=40))])
    api.svc.parse_pending_products()
    assert api.svc.product(pid)["upc"] == "4006381333931"


def test_check_digits():
    import upc
    assert upc.check_digit_ok("036000291452") and upc.check_digit_ok("4006381333931") and upc.check_digit_ok("96385074")
    assert not upc.check_digit_ok("036000291453") and not upc.check_digit_ok("12345") and not upc.check_digit_ok("abc")
    assert upc.clean("0 36000 29145 2") == "036000291452" and upc.clean(None) is None
    assert upc.gtin("036000291452") == upc.gtin("0036000291452")


def test_a_real_barcode_decodes(tmp_path):
    """With zbar installed (as in the Docker image): the barcode's own number, check digit and all."""
    pytest.importorskip("pyzbar.pyzbar")
    barcode = pytest.importorskip("barcode")
    from barcode.writer import ImageWriter
    import upc
    path = barcode.get("upca", "03600029145", writer=ImageWriter()).save(str(tmp_path / "upc"))
    from pathlib import Path
    assert upc.decode([Path(path)]) == "036000291452"
    assert upc.decode([tmp_path / "missing.jpg"]) is None


def test_the_main_photo_shows_the_product(api, model):
    svc = api.svc
    pid = svc.create_product([("label.jpg", jpeg_photo(shade=60)), ("front.jpg", jpeg_photo(shade=120)),
                              ("tag.jpg", jpeg_photo(shade=180))])
    first, front, tag = [i["id"] for i in svc.product(pid)["images"]]
    assert svc.products()[0]["image_id"] == first
    p = api("POST", f"/api/products/{pid}/main", {"image_id": front})[1]
    assert [i["id"] for i in p["images"]] == [front, first, tag]  # the others keep their order, and stay
    assert svc.products()[0]["image_id"] == front and svc.products()[0]["image_url"] == f"/api/images/{front}"
    assert api("POST", f"/api/products/{pid}/main", {"image_id": 999})[0] == 400


def test_search_the_catalog_by_barcode_number(api, model):
    svc = api.svc
    model.product = {"kind": "packaged", "name": "Cola", "brand": "Coke", "size": "12 fl oz", "upc": "049000006346"}
    cola = svc.create_product([("c.jpg", jpeg_photo(shade=70))])
    svc.parse_pending_products()
    assert [p["id"] for p in api("GET", "/api/products?q=0049000006346")[1]["products"]] == [cola]  # EAN-13 form
    assert [p["id"] for p in api("GET", "/api/products?q=coke%20cola")[1]["products"]] == [cola]
    assert api("GET", "/api/products?q=036000291452")[1]["products"] == []


# ------------------------------------------------------------ lines a store prints that aren't items

MEIJER = dict(RECEIPT, store="Meijer", date_printed="10/25/26", total=7.19,
              items=RECEIPT["items"] + [{"name": "SPECIALS", "price": 2.00}, {"name": "MEIJER SAVINGS", "price": -2.00}])


def approve_without(api, rid, *names, **extra):
    items = [{"raw_text": i["raw_text"], "quantity": i["quantity"], "line_total": i["line_total"]}
             for i in api("GET", f"/api/receipts/{rid}")[1]["items"] if i["raw_text"] not in names]
    return api("POST", f"/api/receipts/{rid}", {"items": items, "approve": True, **extra})[1]


def test_lines_taken_out_in_review_are_taken_out_next_time(api, model):
    svc = api.svc
    model.receipt = MEIJER
    svc.create_receipt([("a.png", png(1))])
    svc.parse_pending()
    approve_without(api, 1, "SPECIALS", "MEIJER SAVINGS", merchant="Meijer")
    assert svc.nonitems("meijer") == {"specials", "meijer savings"}

    model.receipt = dict(MEIJER, store="MEIJER #262")  # another spelling of the same store
    svc.store.x("INSERT OR IGNORE INTO stores (norm_name, name) VALUES ('meijer262', 'Meijer')")
    svc.create_receipt([("b.png", png(2))])
    svc.parse_pending()
    r = api("GET", "/api/receipts/2")[1]
    assert [i["raw_text"] for i in r["items"]] == ["BANANAS", "MILK 2% GAL", "BREAD WHT", "BONUS SAVINGS"]
    assert r["auto_removed"] == [{"name": "SPECIALS", "price": 200}, {"name": "MEIJER SAVINGS", "price": -200}]
    assert next(c for c in r["checks"] if c["name"] == "sum")["ok"]
    stored = json.loads(svc.store.one("SELECT parsed_json FROM engine_runs WHERE receipt_id = 2")["parsed_json"])
    assert len(stored["items"]) == 6  # the model's reading is kept as it came
    api("POST", "/api/receipts/2", {"approve": True})
    cats_ = [e["category"] for e in svc.store.q("SELECT category FROM reading_errors WHERE receipt_id = 2")]
    assert sorted(cats_) == ["store_nonitem", "store_nonitem"]  # still counted as the model's mistakes


def test_put_back_a_line_taken_out(api, model):
    svc = api.svc
    model.receipt = MEIJER
    svc.create_receipt([("a.png", png(1))])
    svc.parse_pending()
    approve_without(api, 1, "SPECIALS", "MEIJER SAVINGS", merchant="Meijer")
    svc.create_receipt([("b.png", png(2))])
    svc.parse_pending()
    r = api("POST", "/api/receipts/2/put-back", {"name": "SPECIALS"})[1]
    assert r["items"][-1]["raw_text"] == "SPECIALS" and r["items"][-1]["line_total"] == 200
    assert r["auto_removed"] == [{"name": "MEIJER SAVINGS", "price": -200}]
    assert svc.nonitems("meijer") == {"meijer savings"}  # the store no longer takes it out
    assert api("POST", "/api/receipts/2/put-back", {"name": "GUM"})[0] == 400
    svc.create_receipt([("c.png", png(3))])
    svc.parse_pending()
    assert "SPECIALS" in [i["raw_text"] for i in svc.receipt(3)["items"]]


def test_a_text_approved_as_an_item_is_never_a_non_item(api, model):
    svc = api.svc
    model.receipt = dict(MEIJER, items=RECEIPT["items"] + [{"name": "GROCERY", "price": 10.99}], total=18.18)
    svc.create_receipt([("a.png", png(1))])
    svc.parse_pending()
    api("POST", "/api/receipts/1", {"merchant": "Meijer", "approve": True})  # GROCERY approved as an item
    model.receipt = dict(MEIJER, items=RECEIPT["items"] + [{"name": "GROCERY", "price": 1.49}], total=8.68)
    svc.create_receipt([("b.png", png(2))])
    svc.parse_pending()
    approve_without(api, 2, "GROCERY")
    assert "grocery" not in svc.nonitems("meijer")
    # and approving an item with a text the store's list has undoes that rule
    svc.store.x("INSERT INTO store_nonitems (store, line, raw_text, created_at) VALUES ('meijer', 'bananas', 'BANANAS', 'x')")
    model.receipt = MEIJER
    svc.create_receipt([("c.png", png(3))])
    svc.parse_pending()
    r = svc.receipt(3)
    assert {"name": "BANANAS", "price": 129} in r["auto_removed"]
    items = [{"raw_text": i["raw_text"], "quantity": i["quantity"], "line_total": i["line_total"]} for i in r["items"]]
    api("POST", "/api/receipts/3", {"items": items + [{"raw_text": "BANANAS", "quantity": 1, "line_total": 129}],
                                    "approve": True})  # typed back by hand and approved: an item after all
    assert "bananas" not in svc.nonitems("meijer")


def test_non_items_are_learned_from_receipts_approved_before(api, model):
    svc = api.svc
    model.receipt = MEIJER
    svc.create_receipt([("a.png", png(1))])
    svc.parse_pending()
    approve_without(api, 1, "SPECIALS", "MEIJER SAVINGS", merchant="Meijer")
    svc.store.x("DELETE FROM store_nonitems")  # as if approved before non-items were kept
    assert svc.work_once()["store non-items"] == 2
    assert svc.nonitems("meijer") == {"specials", "meijer savings"}
    assert svc.work_once()["store non-items"] == 0


def test_the_review_page_lists_lines_taken_out(api):
    page = api("GET", "/review/1")[1].decode()
    assert "function removedNote()" in page and "/put-back" in page


def make_budget_db_with_categories(path, rows, categories):
    """budget.db as budget writes it since its categories table (budget commit 862c3cb)."""
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE IF NOT EXISTS transactions (account TEXT, date TEXT, description TEXT, amount INTEGER, "
                "balance INTEGER, category TEXT)")
    con.execute("DELETE FROM transactions")
    con.executemany("INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?)", rows)
    con.execute("CREATE TABLE IF NOT EXISTS categories (name TEXT PRIMARY KEY, "
                "receipt TEXT NOT NULL CHECK (receipt IN ('expected', 'never')))")
    con.execute("DELETE FROM categories")
    con.executemany("INSERT INTO categories VALUES (?, ?)", categories.items())
    con.commit()
    con.close()


def test_charges_that_never_have_a_receipt_are_left_out(api, tmp_path):
    api.svc.budget_db = str(tmp_path / "budget.db")
    rows = [("checking", "2026-10-13", "GIANT EAGLE #4 PURCHASE MENTOR OH", -719, 9281, "Groceries"),
            ("checking", "2026-10-13", "SPOTIFY USA", -719, 8562, "Spotify"),  # the receipt's amount and date too
            ("checking", "2026-10-14", "PROG DIRECT INS", -9800, -1238, "Car Insurance"),
            ("checking", "2026-10-15", "SOME NEW SHOP", -1234, -2472, None),  # no category: may need a receipt
            ("checking", "2026-10-16", "Online Banking transfer", 5000, 2528, "Transfer")]  # money in: never listed
    make_budget_db_with_categories(api.svc.budget_db, rows, {"Groceries": "expected", "Spotify": "never",
                                                             "Car Insurance": "never", "Transfer": "never"})
    api.svc.create_receipt([("r.png", png(1))])  # Giant Eagle, $7.19, 2026-10-12
    api.svc.parse_pending()
    api.svc.edit(1, {"approve": True})
    assert api("POST", "/api/reconcile/run", {})[1] == {"matched": 1, "bank_rows": 5, "bank_new": 5}
    rec = api("GET", "/api/reconcile")[1]
    giant = api.svc.store.one("SELECT id FROM bank_txns WHERE description LIKE 'GIANT EAGLE%'")["id"]
    assert [m["bank_id"] for m in rec["matched"]] == [giant]  # not Spotify, the same amount and date
    assert [b["description"] for b in rec["bank_unmatched"]] == ["SOME NEW SHOP"]
    assert "bank_no_receipt" not in rec  # left out, not reported

    # budget's rules change (the new shop becomes a subscription): taken afresh on the next run, nothing doubled
    rows[3] = rows[3][:5] + ("Subscriptions",)
    make_budget_db_with_categories(api.svc.budget_db, rows, {"Groceries": "expected", "Spotify": "never",
                                                             "Car Insurance": "never", "Transfer": "never",
                                                             "Subscriptions": "never"})
    assert api("POST", "/api/reconcile/run", {})[1] == {"matched": 0, "bank_rows": 5, "bank_new": 0}
    rec = api("GET", "/api/reconcile")[1]
    assert rec["bank_unmatched"] == []


def test_a_charge_marked_as_having_no_receipt(api, tmp_path):
    api.svc.budget_db = str(tmp_path / "budget.db")
    rows = [("checking", "2026-10-13", "GIANT EAGLE #4 PURCHASE MENTOR OH", -719, 9281, "Groceries"),
            ("checking", "2026-10-14", "ATM WITHDRAWAL 1234", -2000, 7281, None),
            ("checking", "2026-10-20", "ATM WITHDRAWAL 1234", -2000, 5281, None)]
    make_budget_db_with_categories(api.svc.budget_db, rows, {"Groceries": "expected"})
    api("POST", "/api/reconcile/run", {})
    atm1, atm2 = [r["id"] for r in api.svc.store.q("SELECT id FROM bank_txns WHERE description LIKE 'ATM%' ORDER BY date")]
    assert api("POST", "/api/reconcile/no-receipt", {"bank_id": atm1})[1] == {"id": atm1, "marked": True,
                                                                             "marked_before": 0}
    rec = api("GET", "/api/reconcile")[1]
    assert [b["id"] for b in rec["bank_unmatched"]] == [atm2, api.svc.store.one(
        "SELECT id FROM bank_txns WHERE description LIKE 'GIANT%'")["id"]]
    assert [b["id"] for b in rec["bank_marked_no_receipt"]] == [atm1]
    # the same kind marked again: a hint that budget's rules would do it every month
    assert api("POST", "/api/reconcile/no-receipt", {"bank_id": atm2})[1]["marked_before"] == 1
    # the mark stays through the next run (budget's rows are copied again), and Undo takes it back
    api("POST", "/api/reconcile/run", {})
    assert len(api("GET", "/api/reconcile")[1]["bank_marked_no_receipt"]) == 2
    api("POST", "/api/reconcile/no-receipt", {"bank_id": atm1, "undo": True})
    rec = api("GET", "/api/reconcile")[1]
    assert atm1 in [b["id"] for b in rec["bank_unmatched"]] and [b["id"] for b in rec["bank_marked_no_receipt"]] == [atm2]
    assert api("POST", "/api/reconcile/no-receipt", {"bank_id": 999})[0] == 400
    assert api("POST", "/api/reconcile/no-receipt", {})[0] == 400


def test_a_charge_marked_no_receipt_is_never_matched(api, tmp_path):
    api.svc.budget_db = str(tmp_path / "budget.db")
    make_budget_db_with_categories(api.svc.budget_db, [
        ("checking", "2026-10-13", "GIANT EAGLE #4 PURCHASE MENTOR OH", -719, 9281, "Groceries")], {})
    api("POST", "/api/reconcile/run", {})
    bid = api.svc.store.one("SELECT id FROM bank_txns")["id"]
    api("POST", "/api/reconcile/no-receipt", {"bank_id": bid})
    api.svc.create_receipt([("r.png", png(1))])  # Giant Eagle, $7.19: would match it
    api.svc.parse_pending()
    api.svc.edit(1, {"approve": True})
    assert api("POST", "/api/reconcile/run", {})[1]["matched"] == 0


def test_the_purchase_date_a_bank_description_prints():
    import reconcile
    row = lambda posted, desc: {"date": posted, "description": desc}  # noqa: E731
    assert reconcile.purchase_date(row("2026-12-14", "MEIJER STORE #309 12/11 PURCHASE MENTOR OH")).isoformat() == "2026-12-11"
    assert reconcile.purchase_date(row("2027-01-02", "WM SUPERCENTER 12/31 PURCHASE")).isoformat() == "2026-12-31"
    assert reconcile.purchase_date(row("2026-12-14", "SPOTIFY USA")).isoformat() == "2026-12-14"  # none printed
    assert reconcile.purchase_date(row("2026-12-14", "SHOP 13/45 PURCHASE")).isoformat() == "2026-12-14"  # not a date
    assert reconcile.purchase_date(row("2026-12-14", "SHOP 11/01 PURCHASE")).isoformat() == "2026-12-14"  # too long before


def two_purchases_of_the_same_amount(api, tmp_path, descriptions):
    """Two receipts for $11.79 at Meijer, 12/11 and 12/13 (TODAY in these tests is 2026-10-31, so October here),
    and the two charges, posted 3 and 2 days later."""
    api.svc.budget_db = str(tmp_path / "budget.db")
    make_budget_db_with_categories(api.svc.budget_db, [
        ("checking", "2026-10-14", descriptions[0], -1179, 100, "Groceries"),
        ("checking", "2026-10-15", descriptions[1], -1179, 200, "Groceries")], {})
    for n, day in enumerate(("2026-10-11", "2026-10-13"), 1):
        api.svc.store.x("INSERT INTO receipts (id, created_at, status, merchant, purchase_date, total) "
                        "VALUES (?, 'x', 'approved', 'meijer', ?, 1179)", n, day)
    assert api("POST", "/api/reconcile/run", {})[1]["matched"] == 2
    return {m["receipt_id"]: api.svc.store.one("SELECT description FROM bank_txns WHERE id = ?", m["bank_id"])["description"]
            for m in api("GET", "/api/reconcile")[1]["matched"]}


def test_same_amount_purchases_pair_by_the_printed_date(api, tmp_path):
    pairs = two_purchases_of_the_same_amount(api, tmp_path, ["MEIJER STORE #309 10/11 PURCHASE MENTOR OH",
                                                             "MEIJER STORE #309 10/13 PURCHASE MENTOR OH"])
    assert pairs == {1: "MEIJER STORE #309 10/11 PURCHASE MENTOR OH", 2: "MEIJER STORE #309 10/13 PURCHASE MENTOR OH"}


def test_same_amount_purchases_pair_in_date_order_without_a_printed_date(api, tmp_path):
    pairs = two_purchases_of_the_same_amount(api, tmp_path, ["MEIJER STORE A", "MEIJER STORE B"])
    assert pairs == {1: "MEIJER STORE A", 2: "MEIJER STORE B"}  # the earliest receipt with the earliest charge


def test_automatic_matches_are_worked_out_again_and_hand_matches_stay(api, tmp_path):
    api.svc.budget_db = str(tmp_path / "budget.db")
    make_budget_db_with_categories(api.svc.budget_db, [
        ("checking", "2026-10-10", "MEIJER STORE # 10/10 PURCHASE", -4869, 100, "Groceries"),
        ("checking", "2026-10-12", "WM SUPERCENTER 10/12 PURCHASE", -2000, 300, "Groceries")], {})
    for rid, merchant, day, total in ((30, "meijer", "2026-10-10", 4869), (81, "meijer", "2026-10-10", 4869),
                                      (90, "Walmart", "2026-10-12", 2000)):
        api.svc.store.x("INSERT INTO receipts (id, created_at, status, merchant, purchase_date, total) "
                        "VALUES (?, 'x', 'approved', ?, ?, ?)", rid, merchant, day, total)
    api("POST", "/api/reconcile/run", {})
    meijer, wm = [r["id"] for r in api.svc.store.q("SELECT id FROM bank_txns ORDER BY id")]
    assert api.svc.store.one("SELECT receipt_id FROM reconcile_matches WHERE bank_id = ?", meijer)["receipt_id"] == 30
    api("POST", "/api/reconcile/match", {"receipt_id": 90, "bank_id": wm})  # by hand (WM's name scores too low)
    # #30 deleted as the duplicate: the next run gives its charge to #81; the hand match stays
    api.svc.delete(30)
    assert api("POST", "/api/reconcile/run", {})[1]["matched"] == 1
    got = {m["receipt_id"]: (m["bank_id"], m["method"]) for m in api("GET", "/api/reconcile")[1]["matched"]}
    assert got == {81: (meijer, "auto"), 90: (wm, "manual")}
    assert api("POST", "/api/reconcile/run", {})[1]["matched"] == 0  # nothing new


def test_a_receipt_scanned_again_goes_to_review(api, model):
    svc = api.svc
    svc.create_receipt([("a.png", png(1))])
    svc.parse_pending()
    api("POST", "/api/receipts/1", {"approve": True})  # Giant Eagle is a known store from now on
    svc.create_receipt([("b.png", png(2))])  # the same receipt, photographed again (another picture)
    svc.parse_pending()
    r = api("GET", "/api/receipts/2")[1]
    dup = next(c for c in r["checks"] if c["name"] == "duplicate")
    assert (r["status"], r["bucket"]) == ("parsed", "review")  # not saved by itself
    assert dup == {"name": "duplicate", "ok": False, "duplicates": [1],
                   "detail": "possibly the same receipt as #1 (same store, date and total)"}
    # Save runs the checks again: still there
    r = api("POST", "/api/receipts/2", {"note": "x"})[1]
    assert any(c["name"] == "duplicate" for c in r["checks"])
    # another spelling of the store is the same store
    model.receipt = dict(RECEIPT, store="GIANT EAGLE #4")
    svc.store.x("INSERT OR IGNORE INTO stores (norm_name, name) VALUES ('gianteagle4', 'Giant Eagle')")
    svc.create_receipt([("c.png", png(3))])
    svc.parse_pending()
    assert next(c for c in svc.receipt(3)["checks"] if c["name"] == "duplicate")["duplicates"] == [1, 2]
    groups = api("GET", "/api/receipts/duplicates")[1]["groups"]
    assert [[x["id"] for x in g] for g in groups] == [[1, 2, 3]]
    assert "function duplicateAlert()" in api("GET", "/review/2")[1].decode()


def test_another_total_is_not_a_duplicate(api, model):
    svc = api.svc
    svc.create_receipt([("a.png", png(1))])
    svc.parse_pending()
    api("POST", "/api/receipts/1", {"approve": True})
    model.receipt = dict(RECEIPT, total=8.19, items=RECEIPT["items"] + [{"name": "GUM", "price": 1.00}])
    svc.create_receipt([("b.png", png(2))])
    svc.parse_pending()
    r = svc.receipt(2)
    assert not any(c["name"] == "duplicate" for c in r["checks"]) and r["status"] == "approved"
    assert api("GET", "/api/receipts/duplicates")[1]["groups"] == []


def test_a_receipt_paid_in_cash(api, tmp_path):
    api.svc.budget_db = str(tmp_path / "budget.db")
    make_budget_db_with_categories(api.svc.budget_db, [
        ("checking", "2026-10-13", "GIANT EAGLE #4 10/12 PURCHASE MENTOR OH", -719, 9281, "Groceries")], {})
    api.svc.store.x("INSERT INTO receipts (id, created_at, status, merchant, purchase_date, total) VALUES "
                    "(17, 'x', 'approved', 'Giant Eagle', '2026-10-05', 847), "
                    "(18, 'x', 'approved', 'Giant Eagle', '2026-10-12', 719)")
    api("POST", "/api/reconcile/run", {})
    assert [r["id"] for r in api("GET", "/api/reconcile")[1]["receipts_unmatched"]] == [17]

    assert api("POST", "/api/reconcile/paid-cash", {"receipt_id": 17})[1] == {"id": 17, "paid_cash": True}
    rec = api("GET", "/api/reconcile")[1]
    assert rec["receipts_unmatched"] == [] and [r["id"] for r in rec["receipts_paid_cash"]] == [17]
    assert api("GET", "/api/reconcile/cash")[1] == {"receipts": [
        {"id": 17, "purchase_date": "2026-10-05", "merchant": "Giant Eagle", "total": 847}]}

    # a matched receipt marked paid cash lets its charge go, and isn't matched again
    api("POST", "/api/reconcile/paid-cash", {"receipt_id": 18})
    api("POST", "/api/reconcile/run", {})
    assert api("GET", "/api/reconcile")[1]["matched"] == []
    assert [r["id"] for r in api("GET", "/api/reconcile/cash")[1]["receipts"]] == [17, 18]

    # Undo: back in reconciliation, out of the cash list
    api("POST", "/api/reconcile/paid-cash", {"receipt_id": 18, "undo": True})
    api("POST", "/api/reconcile/run", {})
    assert [m["receipt_id"] for m in api("GET", "/api/reconcile")[1]["matched"]] == [18]
    assert [r["id"] for r in api("GET", "/api/reconcile/cash")[1]["receipts"]] == [17]
    assert api("POST", "/api/reconcile/paid-cash", {"receipt_id": 999})[0] == 400
    assert api("POST", "/api/reconcile/paid-cash", {})[0] == 400


STORES_TSV = [("WAL-MART", "Walmart"), ("WM SUPERCENTER", "Walmart"), ("WALMART", "Walmart"),
              ("GIANT EAGLE GETGO", "GetGo"), ("GIANT EAGLE", "Giant Eagle"), ("MEIJER", "Meijer")]


def make_budget_db_with_stores(path, rows, stores=STORES_TSV):
    """budget.db as budget writes it since stores.tsv (budget commit 0c0330e): transactions.store and stores."""
    import reconcile
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE transactions (account TEXT, date TEXT, description TEXT, amount INTEGER, balance INTEGER, "
                "category TEXT, store TEXT)")
    con.executemany("INSERT INTO transactions VALUES (?, ?, ?, ?, ?, ?, ?)",
                    [r + (reconcile.store_of([(reconcile.store_key(p), s) for p, s in stores], r[2]),) for r in rows])
    con.execute("CREATE TABLE stores (position INTEGER PRIMARY KEY, pattern TEXT, key TEXT, store TEXT)")
    con.executemany("INSERT INTO stores (pattern, key, store) VALUES (?, ?, ?)",
                    [(p, reconcile.store_key(p), s) for p, s in stores])
    con.commit()
    con.close()


def test_the_store_rule_is_budgets():
    import reconcile
    assert reconcile.store_key("Giant-Eagle #1") == "GIANTEAGLE1" and reconcile.store_key("GetGo") == "GETGO"
    stores = [(reconcile.store_key(p), s) for p, s in STORES_TSV]
    assert reconcile.store_of(stores, "WM SUPERCENTER 12/11 PURCHASE ASHTABULA OH") == "Walmart"
    assert reconcile.store_of(stores, "Walmart Supercenter") == "Walmart"
    assert reconcile.store_of(stores, "GIANT EAGLE GETGO #12") == "GetGo"  # first by position wins
    assert reconcile.store_of(stores, "Sheetz") is None and reconcile.store_of(stores, "") is None


def receipt_at(api, rid, merchant, day, total, raw=None):
    api.svc.store.x("INSERT INTO receipts (id, created_at, status, merchant, merchant_raw, purchase_date, total) "
                    "VALUES (?, 'x', 'approved', ?, ?, ?, ?)", rid, merchant, raw, day, total)


def test_receipts_match_charges_by_budgets_store_names(api, tmp_path):
    api.svc.budget_db = str(tmp_path / "budget.db")
    make_budget_db_with_stores(api.svc.budget_db, [
        ("checking", "2026-10-12", "WM SUPERCENTER 10/11 PURCHASE ASHTABULA OH", -6051, 100, "Groceries"),
        ("checking", "2026-10-14", "GIANT EAGLE GETGO #12 10/13 PURCHASE", -3000, 200, "Motor Fuel"),
        ("checking", "2026-10-16", "CORNER SHOP 10/15 PURCHASE", -999, 300, "Groceries")])
    receipt_at(api, 1, "Walmart Supercenter", "2026-10-11", 6051)  # name score alone: too low (0.4)
    receipt_at(api, 2, "Giant Eagle", "2026-10-13", 3000)  # the name fits, but budget says GetGo: not this charge
    receipt_at(api, 3, "Corner Shop", "2026-10-15", 999)  # no store on either side: the name score, as before
    api("POST", "/api/reconcile/run", {})
    matched = {m["receipt_id"]: api.svc.store.one("SELECT store, description FROM bank_txns WHERE id = ?", m["bank_id"])
               for m in api("GET", "/api/reconcile")[1]["matched"]}
    assert matched == {1: {"store": "Walmart", "description": "WM SUPERCENTER 10/11 PURCHASE ASHTABULA OH"},
                       3: {"store": None, "description": "CORNER SHOP 10/15 PURCHASE"}}


def test_a_hand_match_suggests_a_line_for_budgets_store_list(api, tmp_path):
    api.svc.budget_db = str(tmp_path / "budget.db")
    make_budget_db_with_stores(api.svc.budget_db, [
        ("checking", "2026-10-12", "WM SUPERCENTER 10/11 PURCHASE", -6051, 100, "Groceries"),
        ("checking", "2026-10-14", "MEIJER STORE #309 10/13 PURCHASE", -1179, 200, "Groceries")],
        stores=[("WM SUPERCENTER", "Walmart"), ("MEIJER", "Meijer")])  # no pattern covers WALMART
    receipt_at(api, 1, "Walmart Superctr", "2026-10-11", 6051, raw="WALMART SUPERCTR #3608")
    receipt_at(api, 2, "Meijer", "2026-10-13", 1179)
    api("POST", "/api/reconcile/run", {})
    walmart, meijer = [r["id"] for r in api.svc.store.q("SELECT id FROM bank_txns ORDER BY date")]
    r = api("POST", "/api/reconcile/match", {"receipt_id": 1, "bank_id": walmart})[1]
    assert r == {"ok": True, "suggested_store_line": "WALMART SUPERCTR\tWalmart"}  # the store number left off
    r = api("POST", "/api/reconcile/match", {"receipt_id": 2, "bank_id": meijer})[1]
    assert r == {"ok": True}  # Meijer maps to Meijer already: nothing to suggest


def test_a_product_has_a_budget_line(api, tmp_path):
    api.svc.budget_db = str(tmp_path / "budget.db")
    make_budget_db_with_categories(api.svc.budget_db, [], {"Groceries": "expected", "Household": "expected",
                                                           "Spotify": "never"})
    assert api("GET", "/api/budget/lines")[1] == {"lines": ["Groceries", "Household"]}  # only those with receipts
    api.svc.create_receipt([("r.png", png(1))])
    api.svc.parse_pending()
    items = {i["raw_text"]: i["id"] for i in api.svc.receipt(1)["items"]}

    # set while confirming a match on /items, also for a new product
    res = api("POST", f"/api/items/{items['MILK 2% GAL']}/match", {"new_product": {"name": "Milk"}, "budget_line": "Groceries"})[1]
    milk = res["product_id"]
    assert api("GET", f"/api/products/{milk}")[1]["budget_line"] == "Groceries"
    # a Line budget doesn't have is refused, and nothing is matched
    assert api("POST", f"/api/items/{items['BREAD WHT']}/match", {"new_product": {"name": "Bread"}, "budget_line": "Rent"})[0] == 400
    assert api.svc.store.one("SELECT product_id FROM receipt_items WHERE id = ?", items["BREAD WHT"])["product_id"] is None
    # no Line sent keeps the product's
    api("POST", f"/api/items/{items['BONUS SAVINGS']}/match", {"product_id": milk})
    assert api("GET", f"/api/products/{milk}")[1]["budget_line"] == "Groceries"

    # and on the product page: changed, cleared, kept as a correction
    assert api("POST", f"/api/products/{milk}", {"budget_line": "Household"})[1]["budget_line"] == "Household"
    assert api("POST", f"/api/products/{milk}", {"budget_line": ""})[1]["budget_line"] is None
    assert api("POST", f"/api/products/{milk}", {"budget_line": "Rent"})[0] == 400
    assert [(c["before"], c["after"]) for c in api.svc.store.q(
        "SELECT before, after FROM corrections WHERE field = 'budget_line' ORDER BY id")] == [
        (None, "Groceries"), ("Groceries", "Household"), ("Household", None)]
    page = api("GET", f"/products/{milk}")[1].decode()
    assert "f_line" in page and "/api/budget/lines" in api("GET", "/items")[1].decode()


def test_splits_for_budget(api, tmp_path):
    api.svc.budget_db = str(tmp_path / "budget.db")
    make_budget_db_with_categories(api.svc.budget_db, [
        ("checking", "2026-10-13", "GIANT EAGLE #4 10/12 PURCHASE MENTOR OH", -719, 9281, "Groceries")],
        {"Groceries": "expected", "Household": "expected"})
    api.svc.create_receipt([("r.png", png(1))])  # Giant Eagle $7.19: bananas 1.29, milk 3.99, bread 2.49, savings -1.00
    api.svc.parse_pending()
    items = {i["raw_text"]: i["id"] for i in api.svc.receipt(1)["items"]}
    api.svc.edit(1, {"approve": True})
    api("POST", "/api/reconcile/run", {})
    assert api("GET", "/api/reconcile/splits")[1] == {"receipts": []}  # nothing on a Line yet: left out

    milk = api("POST", f"/api/items/{items['MILK 2% GAL']}/match", {"new_product": {"name": "Milk"},
                                                                     "budget_line": "Groceries"})[1]["product_id"]
    api("POST", f"/api/items/{items['BONUS SAVINGS']}/match", {"product_id": milk})  # a discount counts against it
    api("POST", f"/api/items/{items['BREAD WHT']}/match", {"new_product": {"name": "Bread"}, "budget_line": "Household"})
    api("POST", f"/api/items/{items['BANANAS']}/match", {"new_product": {"name": "Bananas"}})  # no Line: left out
    assert api("GET", "/api/reconcile/splits")[1] == {"receipts": [
        {"receipt_id": 1, "paid_cash": False,
         "bank": {"account": "checking", "date": "2026-10-13", "description": "GIANT EAGLE #4 10/12 PURCHASE MENTOR OH",
                  "amount": -719},
         "lines": {"Groceries": 299, "Household": 249}}]}

    # a Line totaling 0 or less is left out
    api.svc.store.x("UPDATE receipt_items SET line_total = -399 WHERE id = ?", items["BONUS SAVINGS"])
    assert api("GET", "/api/reconcile/splits")[1]["receipts"][0]["lines"] == {"Household": 249}

    # paid cash: no bank, and unmatched approved receipts (or ones in review) aren't listed
    api("POST", "/api/reconcile/paid-cash", {"receipt_id": 1})
    assert api("GET", "/api/reconcile/splits")[1] == {"receipts": [
        {"receipt_id": 1, "paid_cash": True, "lines": {"Household": 249}}]}
    api("POST", "/api/reconcile/paid-cash", {"receipt_id": 1, "undo": True})  # back to unmatched until the next run
    assert api("GET", "/api/reconcile/splits")[1] == {"receipts": []}
    api.svc.store.x("UPDATE receipts SET status = 'parsed' WHERE id = 1")
    api("POST", "/api/reconcile/run", {})
    assert api("GET", "/api/reconcile/splits")[1] == {"receipts": []}

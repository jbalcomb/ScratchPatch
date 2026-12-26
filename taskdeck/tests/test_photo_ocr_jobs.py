"""Photo OCR jobs against a fake photo OCR service (photo-ocr/API.md) on a local socket."""

import email.parser
import email.policy
import http.server as http_server
import json
import os
import threading
import urllib.parse

import pytest

from taskdeck.jobs import photo_ocr
from taskdeck.jobs.photo_ocr import api, find, items, lists, notes, photos, reconcile
from taskdeck.shared import http

RECEIPT = {"id": 17, "status": "parsed", "bucket": "review", "merchant": "Giant Eagle", "purchase_date": "2026-10-12",
           "total": 4519, "tax": 112, "source": "in-store", "photos": 2, "items": 14, "suspect": ["total", "merchant"],
           "created_at": "2026-10-31T18:20:00", "url": "/review/17"}
RETAKE = {**RECEIPT, "id": 18, "bucket": "retake", "merchant": None, "purchase_date": None, "total": None,
          "suspect": ["merchant", "purchase_date", "total", "tax", "items"], "url": "/review/18"}
SUMMARY = {"pending": 2, "review": 3, "retake": 1, "approved": 40, "unmatched_items": 12, "products": 25, "due": 4,
           "products_review": 1, "products_pending": 1, "unreconciled_receipts": 5, "unreconciled_bank": 7}
READ_RECEIPT = {"id": 17, "status": "parsed", "bucket": "review", "merchant": "Giant Eagle", "purchase_date": "2026-10-12",
                "total": 4519, "tax": 112, "items": [{"id": 1}, {"id": 2}, {"id": 3}], "suspect": ["merchant"], "error": None}
READ_PRODUCT = {"id": 26, "status": "ready", "bucket": "auto", "name": "Whole milk", "brand": "Great Value", "size": "1 gal",
                "suspect": [], "error": None}
PRODUCT_TO_CHECK = {"id": 5, "name": "product", "brand": None, "size": "large", "status": "review", "bucket": "review",
                    "suspect": ["name", "size"], "url": "/products/5"}
UNMATCHED = [
    {"id": 201, "receipt_id": 17, "raw_text": "GV WHL MLK GAL", "line_total": 329, "merchant": "Walmart",
     "purchase_date": "2026-10-12", "suggestion": {"product_id": 5, "name": "Whole milk", "by": "text", "score": 0.95}},
    {"id": 202, "receipt_id": 17, "raw_text": "BNNA", "line_total": 129, "merchant": "Walmart",
     "purchase_date": "2026-10-12", "suggestion": {"product_id": 7, "name": "Bananas", "by": "model", "score": 0.82}},
    {"id": 203, "receipt_id": 17, "raw_text": "BAG FEE", "line_total": 10, "merchant": "Walmart",
     "purchase_date": "2026-10-12", "suggestion": None},
    {"id": 204, "receipt_id": 19, "raw_text": "GV WHL MLK GAL", "line_total": 309, "merchant": "Walmart",
     "purchase_date": "2026-10-19", "suggestion": {"product_id": 5, "name": "Whole milk", "by": "text", "score": 0.95}},
    {"id": 205, "receipt_id": 19, "raw_text": "EGGS 12CT", "line_total": 289, "merchant": "Aldi",
     "purchase_date": "2026-10-19", "suggestion": {"product_id": 9, "name": "Eggs", "by": "text", "score": 0.9}},
]
SHOPPING = {"rule": "due when the days since the last purchase reach 90% of the usual days between purchases",
            "items": [{"product_id": 5, "name": "Whole milk", "brand": "Great Value", "size": "1 gal",
                       "last_bought": "2026-10-20", "every_days": 7, "overdue_days": 4, "usual_store": "Walmart",
                       "last_price": 329, "best_price": 309, "best_store": "Aldi"},
                      {"product_id": 9, "name": "Eggs", "brand": None, "size": "12 ct", "last_bought": "2026-10-25",
                       "every_days": 7, "overdue_days": 0, "usual_store": "Aldi", "last_price": 289,
                       "best_price": 289, "best_store": "Aldi"}]}
BANK = {"id": 3, "date": "2026-10-13", "description": "GIANT EAGLE #4", "amount": -4519, "account": "checking"}


def parse_multipart(content_type: str, body: bytes) -> list[tuple[str, str | None, bytes]]:
    """(field name, file name, content) for each part, in order."""
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        f"Content-Type: {content_type}\r\n\r\n".encode() + body)
    return [(p.get_param("name", header="content-disposition"), p.get_filename(), p.get_payload(decode=True))
            for p in msg.iter_parts()]


class FakeService:
    """The endpoints the jobs use. ``errors`` maps "METHOD /path" to (status, body) to fail a request."""

    def __init__(self):
        self.requests, self.errors, self.matched_ids = [], {}, []
        self.health = {"ok": True, "immich": True, "engines": ["qwen3-vl-8b"], "version": 1}
        self.readings = {"/api/receipts/17": READ_RECEIPT, "/api/products/26": READ_PRODUCT}
        self.pending_polls, self.polls = 2, {}
        self.known = {}  # content hash -> where the service has the photo (POST /api/photos/known)
        self.known_requests = []
        fake = self

        class Handler(http_server.BaseHTTPRequestHandler):
            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def _handle(self, method):
                parts = urllib.parse.urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                req = {"method": method, "path": parts.path, "query": dict(urllib.parse.parse_qsl(parts.query)),
                       "content_type": self.headers.get("Content-Type", ""), "body": body}
                # the "which do you have?" question is kept apart, so tests see the uploads first
                (fake.known_requests if parts.path == "/api/photos/known" else fake.requests).append(req)
                status, answer = fake.errors.get(f"{method} {parts.path}") or fake.answer(req)
                data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.server = http_server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, req):
        path, method = req["path"], req["method"]
        if path == "/api/health":
            return 200, self.health
        if path == "/api/photos/known":
            asked = json.loads(req["body"])["hashes"]
            return 200, {"known": {h: w for h, w in self.known.items() if h in asked}}
        if path == "/api/summary":
            return 200, SUMMARY
        if path == "/api/receipts" and method == "GET":
            return 200, {"receipts": [RECEIPT, RETAKE]}
        if path == "/api/receipts" and method == "POST":
            n = sum(1 for p in parse_multipart(req["content_type"], req["body"]) if p[0] == "photo")
            return 201, {"id": 17, "photos": n, "status": "pending"}
        if path == "/api/products" and method == "GET":
            return 200, {"products": [PRODUCT_TO_CHECK]}
        if path == "/api/products" and method == "POST":
            return 201, {"id": 26, "status": "pending"}
        if path in self.readings and method == "GET":  # "pending" until the worker has read it
            self.polls[path] = self.polls.get(path, 0) + 1
            pending = self.polls[path] <= self.pending_polls
            return 200, {"id": 0, "status": "pending"} if pending else self.readings[path]
        if path == "/api/items/unmatched":
            return 200, {"items": UNMATCHED}
        if path.startswith("/api/items/") and path.endswith("/match"):
            item_id = int(path.split("/")[3])
            self.matched_ids.append(item_id)
            same = sum(1 for i in UNMATCHED if i["raw_text"] == next(u["raw_text"] for u in UNMATCHED if u["id"] == item_id))
            return 200, {"matched": same, "product_id": json.loads(req["body"])["product_id"]}
        if path == "/api/shopping-list":
            return 200, SHOPPING
        if path == "/api/reconcile/run":
            return 200, {"matched": 9, "bank_rows": 640, "bank_new": 12}
        if path == "/api/reconcile":
            return 200, {"receipts_unmatched": [RECEIPT], "bank_unmatched": [BANK],
                         "matched": [{"receipt_id": 16, "bank_id": 2, "method": "auto"}]}
        return 404, {"error": f"no route {method} {path}"}

    def calls(self):
        return [(r["method"], r["path"]) for r in self.requests]


@pytest.fixture(autouse=True)
def quick_polls(monkeypatch):
    monkeypatch.setattr(photos, "READ_POLL_SECONDS", 0.01)


@pytest.fixture
def service():
    fake = FakeService()
    yield fake
    fake.server.shutdown()


@pytest.fixture
def settings(service):
    return {"service_url": service.url + "/"}  # a trailing slash is fine


def photo_files(tmp_path, *names):
    paths = []
    for i, name in enumerate(names):
        p = tmp_path / name
        p.write_bytes(f"image {i} {name}".encode() + bytes(range(256)))  # binary content survives
        paths.append(str(p))
    return "\n".join(paths)


def run(plugin, settings, **inputs):
    return plugin.run(inputs, settings=settings)


# ---- package and settings ---------------------------------------------------------------------------

def test_plugins_share_one_settings_set_and_category():
    ids = [p.id for p in photo_ocr.PLUGINS]
    assert ids == ["photo_ocr_capture", "photo_ocr_review", "photo_ocr_unmatched", "photo_ocr_product_photo",
                   "photo_ocr_find_product", "photo_ocr_shopping", "photo_ocr_reconcile", "photo_ocr_handwritten_note",
                   "photo_ocr_cork_board"]
    assert {p.settings_id for p in photo_ocr.PLUGINS} == {"photo_ocr_capture"}
    assert {p.category for p in photo_ocr.PLUGINS} == {"Photo OCR"}
    assert all(p.settings == api.SETTINGS for p in photo_ocr.PLUGINS)
    assert next(f for f in api.SETTINGS if f.name == "service_url").default is None  # no default host


@pytest.mark.parametrize("url,expected", [
    ("", "Set “Photo OCR service URL”"),
    ("ai-workstation.tail1234.ts.net:8443", "must start with https://"),
    ("http://localhost:8093", "localhost"),
    ("https://ai-workstation.tail1234.ts.net:8443", None),
])
def test_check_ready(url, expected):
    problems = photos.CAPTURE.check_ready({"service_url": url})
    if expected is None:
        assert problems == []
    else:
        assert len(problems) == 1 and expected in problems[0].message and problems[0].blocking


def test_check_ready_online(service, settings):
    assert photos.CAPTURE.check_ready_online(settings) == []
    service.health = {"ok": True, "immich": False}
    [problem] = photos.CAPTURE.check_ready_online(settings)
    assert "Immich" in problem.message and not problem.blocking
    assert lists.REVIEW.check_ready_online(settings) == []  # no photos, so Immich doesn't matter
    assert service.calls()[0] == ("GET", "/api/health")


def test_check_ready_online_unreachable_explains_tailscale(monkeypatch):
    monkeypatch.setattr("taskdeck.shared.tailscale.phone_state", lambda host, timeout=1.5: "off")

    def unreachable(method, url, **kw):
        raise http.HttpError("Can't reach ai-box:9: [Errno -2] Name or service not known")
    monkeypatch.setattr(http, "request", unreachable)
    [problem] = photos.CAPTURE.check_ready_online({"service_url": "http://ai-box:9"})
    assert problem.blocking and problem.fix == "recheck"
    assert "isn't connected to Tailscale" in problem.message


def test_check_ready_online_not_the_service(service, settings):
    service.errors["GET /api/health"] = (200, b"<html>hello</html>")
    [problem] = photos.CAPTURE.check_ready_online(settings)
    assert "didn't answer like the photo OCR service" in problem.message


# ---- capture and product photos ----------------------------------------------------------------------

def test_capture_sends_one_multipart_request_in_order(service, settings, tmp_path):
    files = photo_files(tmp_path, "top.jpg", "middle.PNG", "bottom.webp")
    report = run(photos.CAPTURE, settings, photos=files, note="Groceries for the party")
    assert report.ok, report.error
    req = service.requests[0]
    assert (req["method"], req["path"]) == ("POST", "/api/receipts")
    assert service.calls()[1:] == [("GET", "/api/receipts/17")] * 3  # pending, pending, read
    assert req["content_type"].startswith("multipart/form-data; boundary=")
    parts = parse_multipart(req["content_type"], req["body"])
    assert [(name, filename) for name, filename, _ in parts] == [
        ("note", None), ("photo", "top.jpg"), ("photo", "middle.PNG"), ("photo", "bottom.webp")]
    assert parts[0][2] == b"Groceries for the party"
    assert parts[1][2] == b"image 0 top.jpg" + bytes(range(256))
    assert parts[3][2].startswith(b"image 2 bottom.webp")
    assert report.result.title == "Receipt #17: Giant Eagle · $45.19"
    assert report.result.rows == [
        ("Receipt", "#17"), ("Photos", "3"), ("Store", "Giant Eagle"), ("Date", "2026-10-12"), ("Total", "$45.19"),
        ("Tax", "$1.12"), ("Items", "3"), ("Status", "Needs a look"), ("Check", "store"),
        ("Review page", f"{service.url}/review/17")]
    assert report.result.warning.startswith("Some of this reading looks doubtful")
    assert report.result.images == [p[2] for p in parts[1:]]  # the photos sent, beside the reading


def test_capture_without_note_sends_only_photos(service, settings, tmp_path):
    report = run(photos.CAPTURE, settings, photos=photo_files(tmp_path, "r.jpeg"), note="  ")
    assert report.ok
    parts = parse_multipart(service.requests[0]["content_type"], service.requests[0]["body"])
    assert [p[0] for p in parts] == ["photo"]


def test_capture_rejects_bad_files_before_sending(service, settings, tmp_path):
    report = run(photos.CAPTURE, settings, photos=photo_files(tmp_path, "r.heic"))
    assert not report.ok and "r.heic isn't a .jpg, .jpeg, .png, .webp file" in report.error
    report = run(photos.CAPTURE, settings, photos=str(tmp_path / "gone.jpg"))
    assert not report.ok and "Can't read" in report.error
    report = run(photos.CAPTURE, settings, photos="")
    assert not report.ok and "required" in report.error
    assert service.requests == []


def test_server_error_is_the_job_error(service, settings, tmp_path):
    service.errors["POST /api/receipts"] = (400, {"error": "photo 2 is not an image"})
    report = run(photos.CAPTURE, settings, photos=photo_files(tmp_path, "a.jpg", "b.jpg"))
    assert not report.ok and report.error == "photo 2 is not an image"


def test_server_error_without_json(service, settings):
    service.errors["GET /api/shopping-list"] = (502, b"Bad Gateway")
    report = run(lists.SHOPPING, settings)
    assert not report.ok and report.error.startswith("the photo OCR service answered: HTTP 502")


def test_product_photo(service, settings, tmp_path):
    report = run(photos.PRODUCT, settings, photos=photo_files(tmp_path, "front.jpg", "label.jpg"))
    assert report.ok, report.error
    req = service.requests[0]
    assert (req["method"], req["path"]) == ("POST", "/api/products")
    assert [(n, f) for n, f, _ in parse_multipart(req["content_type"], req["body"])] == [
        ("photo", "front.jpg"), ("photo", "label.jpg")]
    assert report.result.title == "Product #26: Great Value Whole milk 1 gal"
    assert report.result.rows == [
        ("Product", "#26"), ("Photos", "2"), ("Name", "Whole milk"), ("Brand", "Great Value"), ("Size", "1 gal"),
        ("Status", "Saved: every check passed"), ("Product page", f"{service.url}/products/26")]
    assert report.result.warning is None and len(report.result.images) == 2


def test_reading_not_done_in_time(service, settings, tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "READ_TIMEOUT_SECONDS", 0)
    service.pending_polls = 99
    report = run(photos.PRODUCT, settings, photos=photo_files(tmp_path, "front.jpg"))
    assert report.ok, report.error
    assert report.result.title == "Product #26 added"
    assert dict(report.result.rows)["Status"] == "still being read"
    assert report.result.text.startswith("Still being read on the workstation")


def test_reading_check_fails_after_the_photos_are_sent(service, settings, tmp_path):
    service.errors["GET /api/receipts/17"] = (500, {"error": "database is locked"})
    report = run(photos.CAPTURE, settings, photos=photo_files(tmp_path, "r.jpg"))
    assert report.ok, report.error  # the receipt is sent; only the wait stopped
    assert report.result.text == "Sent, but the reading couldn't be checked: database is locked"


def test_retake_and_failed_readings(service, settings, tmp_path):
    service.readings["/api/receipts/17"] = {**READ_RECEIPT, "bucket": "retake", "total": None}
    report = run(photos.CAPTURE, settings, photos=photo_files(tmp_path, "r.jpg"))
    assert dict(report.result.rows)["Status"] == "Retake" and report.result.warning.startswith("The total or date")
    service.readings["/api/products/26"] = {"id": 26, "status": "failed", "error": "HTTP 500 from the model"}
    report = run(photos.PRODUCT, settings, photos=photo_files(tmp_path, "p.jpg"))
    assert report.result.warning == "Reading failed: HTTP 500 from the model."


def test_cancel_stops_the_wait(service, settings, tmp_path, monkeypatch):
    from taskdeck.core import Context
    service.pending_polls = 99
    ctx = Context({})
    threading.Timer(0.3, ctx.cancel).start()
    report = photos.PRODUCT.run({"photos": photo_files(tmp_path, "p.jpg")}, ctx=ctx, settings=settings)
    assert report.cancelled and report.steps[-1].name == "wait for reading"


# ---- read-only lists -------------------------------------------------------------------------------------

def test_review_queue(service, settings):
    report = run(lists.REVIEW, settings)
    assert report.ok, report.error
    assert service.calls() == [("GET", "/api/summary"), ("GET", "/api/receipts"), ("GET", "/api/products")]
    assert service.requests[1]["query"] == {"status": "parsed"}
    assert service.requests[2]["query"] == {"status": "review"}
    assert report.result.rows == [
        ("Receipts to review", "3"), ("Receipts to retake", "1"), ("Products to check", "1"),
        ("Waiting to be read", "3"), ("Receipts approved", "40"),
        ("#17 Giant Eagle", "2026-10-12 · $45.19 · review · check: total, store"),
        ("#18 Unknown store", "no date · — · retake · check: store, date, total, tax, items · new photo needed"),
        ("Product #5 product", "large · check: name, size"),
    ]
    assert report.result.text == f"Review them on {service.url}/review"
    assert report.result.warning == "1 photo needs retaking."
    assert report.result.title == "2 receipts and 1 product to check"


def test_shopping_list(service, settings):
    report = run(lists.SHOPPING, settings)
    assert report.ok, report.error
    assert report.result.rows == [
        ("Whole milk · Great Value · 1 gal", "4 days overdue · usually Walmart · last $3.29 · best $3.09 at Aldi"),
        ("Eggs · 12 ct", "due today · usually Aldi · last $2.89 · best $2.89 at Aldi"),
    ]
    assert report.result.title == "2 items due"
    assert report.result.text.startswith("Rule: due when")


def test_dollars():
    assert api.dollars(4519) == "$45.19"
    assert api.dollars(-4519) == "-$45.19"
    assert api.dollars(123456) == "$1,234.56"
    assert api.dollars(None) == "—"


# ---- unmatched items ------------------------------------------------------------------------------------

def test_unmatched_items_preview_has_no_side_effects(service, settings):
    report = run(items.PLUGIN, settings)
    assert report.ok, report.error
    assert service.calls() == [("GET", "/api/items/unmatched")]
    assert report.result.rows[:3] == [
        ("GV WHL MLK GAL (Walmart, 2026-10-12, $3.29)", "→ Whole milk (95%)"),
        ("BNNA (Walmart, 2026-10-12, $1.29)", "→ Bananas (82%)"),
        ("BAG FEE (Walmart, 2026-10-12, $0.10)", "no suggestion"),
    ]
    assert [p["id"] for p in report.result.payload] == [201, 204, 205]  # score >= 0.9 only
    lines = report.result.text.splitlines()
    assert lines[:4] == ["Accept suggestions will match these 3 items:", "• GV WHL MLK GAL → Whole milk",
                         "• GV WHL MLK GAL → Whole milk", "• EGGS 12CT → Eggs"]


def test_accept_suggestions(service, settings):
    payload = run(items.PLUGIN, settings).result.payload
    ok, message = items.PLUGIN.try_commit(payload, settings)
    assert ok, message
    # 204 has the same text as 201: matching 201 already applied it there.
    assert service.matched_ids == [201, 205]
    bodies = [json.loads(r["body"]) for r in service.requests if r["path"].endswith("/match")]
    assert bodies == [{"product_id": 5}, {"product_id": 9}]
    assert message == "Accepted 3 suggestions: 3 receipt lines matched."


def test_accept_suggestions_reports_failures(service, settings):
    payload = run(items.PLUGIN, settings).result.payload
    service.errors["POST /api/items/205/match"] = (404, {"error": "item 205 not found"})
    ok, message = items.PLUGIN.try_commit(payload, settings)
    assert ok and message.endswith("Not accepted: EGGS 12CT: item 205 not found")
    for item_id in (201, 204, 205):  # 204 is tried when 201, with the same text, fails
        service.errors[f"POST /api/items/{item_id}/match"] = (500, {"error": "database is locked"})
    ok, message = items.PLUGIN.try_commit(payload, settings)
    assert not ok and "Nothing was accepted" in message and "database is locked" in message


def test_nothing_to_accept(service, settings, monkeypatch):
    monkeypatch.setattr(service, "answer", lambda req: (200, {"items": UNMATCHED[1:3]}))
    report = run(items.PLUGIN, settings)
    assert report.ok and report.result.payload is None
    assert report.result.text.startswith("No suggestion scores 90% or more")


# ---- reconciliation --------------------------------------------------------------------------------------

def test_reconcile_matches_against_budget(service, settings):
    report = run(reconcile.PLUGIN, settings)
    assert report.ok, report.error
    assert service.calls() == [("POST", "/api/reconcile/run"), ("GET", "/api/reconcile")]
    assert reconcile.PLUGIN.fields == ()  # bank files are imported in the budget project, not here
    assert report.result.rows == [
        ("New bank charges from budget", "12"), ("Matched now", "9"),
        ("Receipts with no bank charge", "1"), ("Bank charges with no receipt", "1"),
        ("#17 Giant Eagle", "2026-10-12 · $45.19 · review · check: total, store · no bank charge"),
        ("Bank 2026-10-13 GIANT EAGLE #4", "-$45.19 · checking · no receipt"),
    ]
    assert report.result.title == "1 receipt and 1 bank charge unmatched"


def test_jobs_refuse_to_run_without_url(service):
    report = run(lists.SHOPPING, {"service_url": ""})
    assert not report.ok and "Set the photo OCR service URL" in report.error
    assert service.requests == []


def test_multipart_helper_escapes_names():
    body, ctype = http.multipart([("note", "a\r\nb")], [("photo", 'we"ird.jpg', b"x")])
    parts = parse_multipart(ctype, body)
    assert parts[0] == ("note", None, b"a\r\nb")
    assert parts[1][1] == "we%22ird.jpg" and parts[1][2] == b"x"
    assert b"Content-Type: image/jpeg" in body


def test_several_products_at_once(service, settings, tmp_path, monkeypatch):
    """Groups separated by a blank line: one product each, sent in order, read together, one row each."""
    monkeypatch.setattr(photos, "READ_TIMEOUT_SECONDS", 0.2)
    a, b, c, d = photo_files(tmp_path, "milk-front.jpg", "milk-label.jpg", "soap.jpg", "eggs.jpg").splitlines()
    ids = iter([26, 27, 28])
    plain = service.answer

    def answer(req):
        if req["method"] == "POST" and req["path"] == "/api/products":
            if b"soap.jpg" in req["body"]:
                return 400, {"error": "soap.jpg is not a photo"}
            return 201, {"id": next(ids), "status": "pending"}
        return plain(req)

    service.answer = answer
    service.pending_polls = 0
    service.readings["/api/products/27"] = {"id": 27, "status": "review", "bucket": "review", "name": "Eggs",
                                            "brand": None, "size": "large", "suspect": ["size"]}
    service.readings["/api/products/28"] = {"id": 28, "status": "pending"}  # never read in time
    report = run(photos.PRODUCT, settings, photos=f"{a}\n{b}\n\n{c}\n\n{d}\n\n{c}")
    assert report.ok, report.error
    posts = [parse_multipart(r["content_type"], r["body"]) for r in service.requests if r["method"] == "POST"]
    assert [[f for _, f, _ in p] for p in posts] == [["milk-front.jpg", "milk-label.jpg"], ["soap.jpg"],
                                                       ["eggs.jpg"], ["soap.jpg"]]
    assert report.result.rows == [
        ("1. #26", "Great Value Whole milk 1 gal · Saved: every check passed"),
        ("Product 2", "not sent: soap.jpg is not a photo"),
        ("3. #27", "Eggs large · Needs a look · check size"),
        ("Product 4", "not sent: soap.jpg is not a photo"),
        ("Products page", f"{service.url}/products"),
    ]
    assert report.result.title == "2 of 4 products sent · 2 read"
    assert report.result.warning == "1 needs a look: check it on the review page."
    assert report.result.images == [a, c, d, c]  # the first photo of each product


def test_products_all_refused_is_an_error(service, settings, tmp_path):
    service.errors["POST /api/products"] = (503, {"error": "the workstation is busy"})
    report = run(photos.PRODUCT, settings, photos=photo_files(tmp_path, "a.jpg", "b.jpg").replace("\n", "\n\n"))
    assert not report.ok and report.error == "the workstation is busy"


def test_grouped_field_value():
    from taskdeck.core import Field, join_groups, split_groups
    f = Field.files("photos", "Photos", grouped="product")
    assert f.coerce("a.jpg\nb.jpg\n\n\nc.jpg\n  \n") == [["a.jpg", "b.jpg"], ["c.jpg"]]
    assert Field.files("photos", "Photos").coerce("a.jpg\n\nc.jpg") == ["a.jpg", "c.jpg"]
    assert join_groups(split_groups("a\nb\n\nc")) == "a\nb\n\nc"


def test_camera_photos_are_kept_only_until_sent(service, settings, tmp_path, monkeypatch):
    """Photos from TaskDeck's camera are deleted once the receipt is sent; photos picked from the phone stay;
    a failed send deletes nothing. The result still shows the photos (as the bytes that were sent)."""
    from taskdeck.shared import files as storage
    monkeypatch.setenv("TASKDECK_DATA_DIR", str(tmp_path / "app"))
    shot = storage.camera_dir() / "receipt-1.jpg"
    shot.write_bytes(b"camera photo")
    [own] = photo_files(tmp_path, "from-gallery.jpg").splitlines()

    service.errors["POST /api/receipts"] = (503, {"error": "busy"})
    assert not run(photos.CAPTURE, settings, photos=f"{shot}\n{own}").ok
    assert shot.exists()
    del service.errors["POST /api/receipts"]
    report = run(photos.CAPTURE, settings, photos=f"{shot}\n{own}")
    assert report.ok, report.error
    assert not shot.exists() and os.path.exists(own)
    assert report.result.images[0] == b"camera photo"


def test_receipt_field_offers_the_camera():
    [field] = [f for f in photos.CAPTURE.fields if f.name == "photos"]
    assert field.camera == "receipt" and field.preview
    [product_field] = photos.PRODUCT.fields
    assert product_field.camera == "page"  # products: the plain camera


def test_receipt_result_says_why_and_lists_the_items(service, settings, tmp_path):
    service.readings["/api/receipts/17"] = {
        **READ_RECEIPT, "location": "Mentor, OH", "tax": 112, "total": 4519,
        "items": [{"raw_text": "BANANAS", "quantity": 1, "line_total": 129},
                  {"raw_text": "GV WHL MLK GAL", "quantity": 2, "line_total": 658},
                  {"raw_text": "BONUS SAVINGS", "quantity": None, "line_total": -100}],
        "checks": [{"name": "sum", "ok": False, "detail": "items + tax = 7.99, total = 45.19"},
                   {"name": "date", "ok": True, "detail": "2026-10-12"},
                   {"name": "store", "ok": False, "detail": "new store: Giant Eagle"}],
        "disagreements": {"total": {"qwen3-vl-8b": 4519, "tesseract+llm": 4591}},
        "runs": [{"engine": "qwen3-vl-8b", "seconds": 41.6, "error": None}]}
    report = run(photos.CAPTURE, settings, photos=photo_files(tmp_path, "r.jpg"))
    rows = dict(report.result.rows)
    assert rows["Store"] == "Giant Eagle · Mentor, OH" and rows["Items"] == "3"
    assert rows["Why"] == ("items + tax = 7.99, total = 45.19; new store: Giant Eagle; "
                           "the engines read total differently")
    assert rows["Read by"] == "qwen3-vl-8b in 42 s"
    assert report.result.table_title == "Items read (3)"
    assert report.result.table == [("BANANAS", "$1.29"), ("GV WHL MLK GAL ×2", "$6.58"), ("BONUS SAVINGS", "-$1.00")]
    assert report.result.text == "Items + tax = $7.99 (total on the receipt $45.19)"
    assert "GV WHL MLK GAL ×2       $6.58" in report.result.as_plain_text()  # Copy keeps them in columns


def test_a_new_store_is_said_plainly(service, settings, tmp_path):
    service.readings["/api/receipts/17"] = {
        **READ_RECEIPT, "checks": [{"name": "sum", "ok": True, "detail": "x"},
                                   {"name": "store", "ok": False, "detail": "new store: Giant Eagle"}]}
    report = run(photos.CAPTURE, settings, photos=photo_files(tmp_path, "r.jpg"))
    assert dict(report.result.rows)["Status"] == "Needs a look: first receipt from this store"
    assert report.result.warning.startswith("First receipt from Giant Eagle: check it once on the review page")


# ---- handwritten notes and cork boards ----------------------------------------------------------------

NOTE_TEXT = "# Pi:\nClaude Code → Open Code → Pi\nUltimate Pi: [DEV?]\n[box]\n- Docker\n- [tailscale?]"


def note_service(service, readings):
    """POST /api/notes answers ids 40, 41, ...; GET /api/notes/<id> the given readings after one pending poll."""
    ids, plain = iter(range(40, 60)), service.answer

    def answer(req):
        if req["method"] == "POST" and req["path"] == "/api/notes":
            parts = parse_multipart(req["content_type"], req["body"])
            return 201, {"id": next(ids), "photos": sum(1 for p in parts if p[0] == "photo"), "status": "pending"}
        return plain(req)

    service.answer = answer
    service.pending_polls = 1
    for nid, reading in readings.items():
        service.readings[f"/api/notes/{nid}"] = reading


def posted_notes(service):
    return [parse_multipart(r["content_type"], r["body"]) for r in service.requests
            if r["method"] == "POST" and r["path"] == "/api/notes"]


def test_a_handwritten_note_shows_its_transcript_and_unsure_words(service, settings, tmp_path):
    note_service(service, {40: {"id": 40, "status": "read", "transcript": NOTE_TEXT}})
    report = run(notes.NOTE, settings, photos=photo_files(tmp_path, "p1.jpg", "p2.jpg"), event="AI meetup",
                 written_on="2026-10-24")
    assert report.ok, report.error
    [parts] = posted_notes(service)
    assert [(n, f, d if f is None else None) for n, f, d in parts] == [
        ("kind", None, b"handwritten"), ("event", None, b"AI meetup"), ("written_on", None, b"2026-10-24"),
        ("photo", "p1.jpg", None), ("photo", "p2.jpg", None)]
    r = report.result
    assert r.title == "Note #40: Pi:" and r.text == NOTE_TEXT and len(r.images) == 2
    assert r.rows == [("Note", "#40"), ("Photos", "2"), ("Unsure words", "DEV, tailscale"),
                      ("Review page", f"{service.url}/notes/40")]
    assert r.warning == "The model wasn't sure of 2 words: fix them on the review page, then approve."


def test_several_notes_at_once_and_the_photo_date_by_default(service, settings, tmp_path):
    note_service(service, {40: {"id": 40, "status": "read", "transcript": "Wake-Up 0500"},
                           41: {"id": 41, "status": "failed", "error": "the model returned nothing"}})
    a, b, c = photo_files(tmp_path, "a.jpg", "b.jpg", "c.jpg").splitlines()
    report = run(notes.NOTE, settings, photos=f"{a}\n{b}\n\n{c}")
    assert report.ok, report.error
    sent = posted_notes(service)
    assert [[f for _, f, _ in p if f] for p in sent] == [["a.jpg", "b.jpg"], ["c.jpg"]]
    assert all(n != "written_on" and n != "event" for p in sent for n, _, _ in p)  # the service takes the photo's date
    assert report.result.title == "2 notes sent"
    assert report.result.rows == [("1. #40", "Wake-Up 0500"), ("2. #41", "reading failed: the model returned nothing"),
                                  ("Notes page", f"{service.url}/notes")]


def test_a_bad_date_is_caught_before_sending(service, settings, tmp_path):
    report = run(notes.NOTE, settings, photos=photo_files(tmp_path, "a.jpg"), written_on="Oct 24")
    assert not report.ok and "2026-11-15" in report.error and posted_notes(service) == []


def test_a_cork_board_is_one_note_of_all_its_photos(service, settings, tmp_path):
    note_service(service, {40: {"id": 40, "status": "read", "transcript": "## top left - plan\nShip it"}})
    report = run(notes.BOARD, settings, board="Job search", photos=photo_files(tmp_path, "left.jpg", "right.jpg"))
    assert report.ok, report.error
    [parts] = posted_notes(service)
    assert [(n, d) for n, f, d in parts if f is None] == [("kind", b"board"), ("board", b"Job search")]
    assert [f for _, f, _ in parts if f] == ["left.jpg", "right.jpg"]
    assert report.result.title == "Board #40: top left - plan" and report.result.rows[0] == ("Board", "#40")
    assert report.result.warning == "Check it against the photo on the review page, then approve."


def test_note_camera_photos_are_deleted_once_sent(service, settings, tmp_path, monkeypatch):
    from taskdeck.shared import files as storage
    monkeypatch.setenv("TASKDECK_DATA_DIR", str(tmp_path / "app"))
    note_service(service, {40: {"id": 40, "status": "read", "transcript": "x"}})
    shot = storage.camera_dir() / "page-1.jpg"
    shot.write_bytes(b"camera page")
    report = run(notes.NOTE, settings, photos=str(shot))
    assert report.ok, report.error
    assert not shot.exists() and report.result.images == [b"camera page"]


def test_note_fields_offer_the_plain_camera():
    by_name = {f.name: f for f in notes.NOTE.fields}
    assert by_name["photos"].camera == "page" and by_name["photos"].grouped == "note"
    board = {f.name: f for f in notes.BOARD.fields}
    assert board["photos"].camera == "page" and not board["photos"].grouped and board["board"].required



# ---- photos already sent are not uploaded again --------------------------------------------------------

def known_as(service, path, kind, id_, url):
    from taskdeck.shared import photos as shared
    with open(path, "rb") as f:
        service.known[shared.content_hash(f.read())] = {"kind": kind, "id": id_, "url": url}


def uploads(service):
    return [r["path"] for r in service.requests if r["method"] == "POST" and r["path"] != "/api/photos/known"]


def test_a_receipt_photo_already_sent_is_not_uploaded(service, settings, tmp_path):
    a, b = photo_files(tmp_path, "a.jpg", "b.jpg").splitlines()
    known_as(service, a, "receipt", 12, "/review/12")
    report = run(photos.CAPTURE, settings, photos=f"{a}\n{b}")
    assert not report.ok and uploads(service) == []
    assert report.error == f"a.jpg was already sent: receipt #12 ({service.url}/review/12). Nothing was uploaded."


def test_products_already_sent_are_skipped_and_the_rest_go(service, settings, tmp_path, monkeypatch):
    monkeypatch.setattr(photos, "READ_TIMEOUT_SECONDS", 0.2)
    service.pending_polls = 0
    a, b = photo_files(tmp_path, "milk.jpg", "eggs.jpg").splitlines()
    known_as(service, b, "product", 5, "/products/5")
    report = run(photos.PRODUCT, settings, photos=f"{a}\n\n{b}")
    assert report.ok, report.error
    assert uploads(service) == ["/api/products"]  # milk only
    assert ("Product 2", f"not sent: eggs.jpg was already sent: product #5 ({service.url}/products/5)") in report.result.rows


def test_a_note_already_sent_is_said_and_not_uploaded(service, settings, tmp_path):
    [a] = photo_files(tmp_path, "page.jpg").splitlines()
    known_as(service, a, "note", 40, "/notes/40")
    report = run(notes.NOTE, settings, photos=a)
    assert not report.ok and uploads(service) == []
    assert report.error == f"page.jpg was already sent: note #40 ({service.url}/notes/40)"


def test_an_older_service_without_the_question_still_gets_the_photos(service, settings, tmp_path):
    service.errors["POST /api/photos/known"] = (404, {"error": "nothing at /api/photos/known"})
    report = run(photos.CAPTURE, settings, photos=photo_files(tmp_path, "r.jpg"))
    assert report.ok, report.error
    assert uploads(service) == ["/api/receipts"] and len(service.known_requests) == 1


def test_the_checksum_matches_the_service():
    """The same bytes as photo-ocr's tests (photohash.TEST_JPEG): the phone and the service agree."""
    from taskdeck.shared import photos as shared
    assert shared.content_hash(shared.TEST_JPEG) == shared.TEST_JPEG_HASH == \
        "jpeg:f77063059e61274863b1f2d6d3cb2a43d4160d8bcf9cc3230d0e16d18a6ca5d0"
    assert shared.content_hash(b"not a jpeg").startswith("file:")



# ---- find product --------------------------------------------------------------------------------------

CATALOG = [{"id": 5, "name": "Whole milk", "brand": "Great Value", "size": "1 gal", "upc": "036000291452", "purchases": 3,
            "status": "ready", "image_url": "/api/images/50", "image_turn": 90, "url": "/products/5"},
           {"id": 7, "name": "Jeans", "brand": "Levi's", "size": "34W 32L", "upc": None, "purchases": 0,
            "status": "review", "image_url": None, "url": "/products/7"}]


def catalog_service(service, products):
    plain = service.answer

    def answer(req):
        if req["path"] == "/api/products" and req["method"] == "GET":
            return 200, {"products": products}
        if req["path"].startswith("/api/images/"):
            return 200, b"\xff\xd8 thumbnail of " + req["path"].encode() + b" " + json.dumps(req["query"]).encode()
        return plain(req)

    service.answer = answer


def test_find_product_shows_matches_by_their_main_photo(service, settings):
    catalog_service(service, CATALOG)
    report = run(find.PLUGIN, settings, query="milk")
    assert report.ok, report.error
    assert service.requests[0]["query"] == {"q": "milk"}
    r = report.result
    assert r.title == "2 products match “milk”"
    assert r.rows == [("#5 Great Value Whole milk 1 gal", f"UPC 036000291452 · bought 3× · {service.url}/products/5"),
                      ("#7 Levi's Jeans 34W 32L", f"to check · {service.url}/products/7")]
    assert r.images == [b'\xff\xd8 thumbnail of /api/images/50 {"w": "400", "t": "90"}']  # upright, small


def test_find_product_when_nothing_matches(service, settings):
    catalog_service(service, [])
    report = run(find.PLUGIN, settings, query="caviar")
    assert report.ok and report.result.title == "No product matches “caviar”"
    assert report.result.text == "Not in the catalog yet: add it with Product photo."


def test_a_missing_thumbnail_still_lists_the_product(service, settings):
    catalog_service(service, CATALOG[:1])
    service.errors["GET /api/images/50"] = (404, {"error": "no image 50"})
    report = run(find.PLUGIN, settings, query="")
    assert report.ok and report.result.title == "1 product in the catalog" and report.result.images == []


def test_product_camera_photos_go_once_sent(service, settings, tmp_path, monkeypatch):
    from taskdeck.shared import files as storage
    monkeypatch.setenv("TASKDECK_DATA_DIR", str(tmp_path / "app"))
    monkeypatch.setattr(photos, "READ_TIMEOUT_SECONDS", 0.2)
    shot = storage.camera_dir() / "product-1.jpg"
    shot.write_bytes(b"camera product photo")
    report = run(photos.PRODUCT, settings, photos=str(shot))
    assert report.ok, report.error
    assert not shot.exists()


def test_a_check_that_fails_for_a_moment_is_tried_again(service, settings, tmp_path):
    """The phone's network blinks while waiting (Wi-Fi to mobile data, Tailscale reconnecting): the reading still
    arrives; only failures READ_TRIES times in a row give up."""
    plain, fails = service.answer, {"left": photos.READ_TRIES - 1}

    def answer(req):
        if req["method"] == "GET" and req["path"] == "/api/receipts/17" and fails["left"]:
            fails["left"] -= 1
            return 503, {"error": "Can't reach the workstation for a moment"}
        return plain(req)

    service.answer = answer
    service.pending_polls = 0
    report = run(photos.CAPTURE, settings, photos=photo_files(tmp_path, "r.jpg"))
    assert report.ok, report.error
    assert report.result.title.startswith("Receipt #17: Giant Eagle")


def test_reconcile_says_what_was_left_out_as_never_having_a_receipt(service, settings):
    plain = service.answer

    def answer(req):
        if req["path"] == "/api/reconcile":
            return 200, {"receipts_unmatched": [], "bank_unmatched": [], "matched": [],
                         "bank_no_receipt": {"count": 3, "by_category": {"Spotify": 2, "Car Insurance": 1}},
                         "bank_marked_no_receipt": [{"id": 4, "date": "2026-10-14", "description": "ATM"}]}
        return plain(req)

    service.answer = answer
    report = run(reconcile.PLUGIN, settings)
    assert report.ok, report.error
    assert ("Left out: never have a receipt", "3 · Spotify 2, Car Insurance 1") in report.result.rows
    assert ("Marked as no receipt by hand", "1") in report.result.rows
    assert report.result.title == "Everything is matched"

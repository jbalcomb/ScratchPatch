"""PDF Parser job against a fake PDF parser service (pdf-parser/README.md) on a local socket."""

import email.parser
import email.policy
import http.server as http_server
import json
import threading
import urllib.parse

import pytest

from taskdeck.core import PluginRegistry
from taskdeck.jobs import pdf_parser

SUMMARY = {"pages": 12, "text_pages": 11, "scanned_pages": 1, "text_blocks": 140, "tables": 3, "images_kept": 8,
           "images_needs_review": 1, "images_duplicate": 2, "images_merged": 0, "images_small": 5,
           "vision": {"requests": 4, "failed": 1, "available": True, "stopped": None, "model": "qwen3-vl-8b"}}
JOB = {"id": "20261108-101500-abc123", "file": "report.pdf", "status": "queued", "step": None, "error": None,
       "summary": None, "url": "/jobs/20261108-101500-abc123/", "zip": "/jobs/20261108-101500-abc123.zip"}


class FakeService:
    def __init__(self):
        self.requests, self.uploads = [], []
        self.health = {"ok": True, "vision": {"state": "ok", "model": "qwen3-vl-8b"}, "tesseract": True, "queued": 0}
        self.statuses = [{**JOB, "status": "running", "step": "page 3 of 12", "page": 3, "pages": 12},
                         {**JOB, "status": "done", "summary": SUMMARY}]
        self.upload_answer = (202, JOB)
        self.jobs = []
        fake = self

        class Handler(http_server.BaseHTTPRequestHandler):
            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def _handle(self, method):
                path = urllib.parse.urlsplit(self.path).path
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.requests.append((method, path))
                if method == "POST" and path == "/api/jobs":
                    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                        f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode() + body)
                    fake.uploads += [(p.get_param("name", header="content-disposition"), p.get_filename(),
                                      p.get_payload(decode=True)) for p in msg.iter_parts()]
                    status, answer = fake.upload_answer
                elif path == "/api/jobs":
                    status, answer = 200, {"jobs": fake.jobs}
                elif path == "/api/health":
                    status, answer = 200, fake.health
                elif path == f"/api/jobs/{JOB['id']}":
                    status, answer = 200, fake.statuses.pop(0) if len(fake.statuses) > 1 else fake.statuses[0]
                else:
                    status, answer = 404, {"error": "not found"}
                data = json.dumps(answer).encode()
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


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(pdf_parser, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(pdf_parser, "_limits", {})          # no limit remembered from another test
    fake = FakeService()
    yield fake
    fake.server.shutdown()


@pytest.fixture
def pdf(tmp_path):
    path = tmp_path / "report.pdf"
    path.write_bytes(b"%PDF-1.7\n" + bytes(range(256)))
    return path


def run(service, **inputs):
    return pdf_parser.PLUGIN.run(inputs, settings={"service_url": service.url})


def test_discovered():
    registry = PluginRegistry().discover()
    assert registry.get("pdf_parser") is pdf_parser.PLUGIN and "pdf_parser" not in registry.errors


def test_sends_the_pdf_waits_and_summarizes(service, pdf):
    report = run(service, pdf=str(pdf))
    assert report.ok, report.error
    assert service.requests == [("GET", "/api/health"), ("POST", "/api/jobs")] + [("GET", f"/api/jobs/{JOB['id']}")] * 2
    assert service.uploads == [("pdf", "report.pdf", pdf.read_bytes())]
    r = report.result
    assert r.title == "report.pdf: 12 pages, 3 tables, 8 images kept, 1 to review"
    assert r.rows == [("Pages", "12 (1 scanned, OCR'd)"), ("Text blocks", "140"), ("Tables", "3"),
                      ("Images kept", "8"), ("Needs review", "1"), ("Also", "2 duplicate, 5 icons"),
                      ("Vision checks", "4 (1 failed)"),
                      ("Output folder", f"{service.url}/jobs/{JOB['id']}/"),
                      ("Review", f"{service.url}/jobs/{JOB['id']}/review/"),
                      ("Download (.zip)", f"{service.url}/jobs/{JOB['id']}.zip")]
    assert r.warning.startswith("1 image needs a look")


def test_says_where_the_service_is(service, pdf):
    from taskdeck.core import Context

    said = []
    ctx = Context({}, on_status=lambda text, fraction: said.append((text, fraction)))
    report = pdf_parser.PLUGIN.run({"pdf": str(pdf)}, ctx=ctx, settings={"service_url": service.url})
    assert report.ok, report.error
    assert said == [("Workstation: queued", None), ("Workstation: page 3 of 12", 0.25)]


def test_vision_stopped_is_a_warning(service, pdf):
    service.statuses = [{**JOB, "status": "done", "summary": {
        **SUMMARY, "images_needs_review": 0,
        "vision": {"requests": 3, "failed": 3, "available": False, "stopped": "3 vision requests in a row failed"}}}]
    report = run(service, pdf=str(pdf))
    assert report.ok and report.result.warning == ("Images weren't checked by the vision model: "
                                                   "3 vision requests in a row failed.")


def test_failed_job_is_the_error(service, pdf):
    service.statuses = [{**JOB, "status": "failed", "error": "ValueError: the PDF is password-protected"}]
    report = run(service, pdf=str(pdf))
    assert not report.ok and report.error == "report.pdf couldn't be parsed: ValueError: the PDF is password-protected"


def test_still_parsing_after_the_wait(service, pdf, monkeypatch):
    monkeypatch.setattr(pdf_parser, "WAIT_SECONDS", 0)
    service.upload_answer = (202, {**JOB, "status": "running", "step": "page 2 of 12"})
    report = run(service, pdf=str(pdf))
    assert report.ok and report.result.title == "report.pdf: still parsing (page 2 of 12)"
    assert ("Output folder", f"{service.url}/jobs/{JOB['id']}/") in report.result.rows


def test_bad_files_are_refused_before_sending(service, tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("hi")
    assert "isn't a .pdf file" in run(service, pdf=str(notes)).error
    fake = tmp_path / "fake.pdf"
    fake.write_bytes(b"hello")
    assert "doesn't look like a PDF" in run(service, pdf=str(fake)).error
    assert "Can't read" in run(service, pdf=str(tmp_path / "gone.pdf")).error
    assert "required" in run(service, pdf="").error
    assert service.requests == []


def test_service_error_is_the_job_error(service, pdf):
    service.upload_answer = (400, {"error": "report.pdf isn't a PDF"})
    report = run(service, pdf=str(pdf))
    assert not report.ok and report.error == "report.pdf isn't a PDF"


def test_readiness(service):
    plugin = pdf_parser.PLUGIN
    settings = {"service_url": service.url}
    assert plugin.check_ready_online(settings) == []
    service.health = {**service.health, "vision": {"state": "unavailable", "message": "qwen3-vl-8b can't take images"},
                      "tesseract": False}
    problems = plugin.check_ready_online(settings)
    assert [p.blocking for p in problems] == [False, False]
    assert "qwen3-vl-8b can't take images" in problems[0].message and "Tesseract" in problems[1].message
    assert plugin.check_ready({"service_url": "http://localhost:8096"})[0].message.startswith(
        "the PDF parser service URL points at the phone itself")
    assert plugin.resolve_settings({})["service_url"] == pdf_parser.DEFAULT_URL
    assert plugin.clean_settings({"service_url": "pdf-parser.example.ts.net/"})["service_url"] == \
        "https://pdf-parser.example.ts.net"


def test_unreachable_service_blocks(monkeypatch):
    problems = pdf_parser.PLUGIN.check_ready_online({"service_url": "http://127.0.0.1:9"})
    assert problems and problems[0].blocking and problems[0].fix == "recheck"


def test_jobs_lists_the_latest_with_links(service):
    other = "20261108-090000-def456"
    service.jobs = [
        {**JOB, "status": "running", "step": "page 3 of 12", "created": "2026-11-15T09:05:00"},
        {**JOB, "id": other, "file": "manual.pdf", "status": "done", "summary": SUMMARY, "created": "2026-11-08T09:00:00",
         "url": f"/jobs/{other}/", "zip": f"/jobs/{other}.zip"},
        {**JOB, "file": "broken.pdf", "status": "failed", "error": "ValueError: the PDF is password-protected",
         "created": "2026-11-07T12:30:00"}]
    report = pdf_parser.JOBS.run({}, settings={"service_url": service.url})
    assert report.ok, report.error
    assert service.requests == [("GET", "/api/jobs")]
    r = report.result
    assert r.title == "Latest 3 PDF Parser jobs"
    assert r.rows == [
        ("report.pdf  15 Nov 09:05", "running: page 3 of 12"),
        ("manual.pdf  8 Nov 09:00", f"12 pages · 3 tables · 8 images kept · 1 to review\n"
                                    f"Files: {service.url}/jobs/{other}/\nReview: {service.url}/jobs/{other}/review/\n"
                                    f"Download (.zip): {service.url}/jobs/{other}.zip"),
        ("broken.pdf  7 Nov 12:30", "failed: ValueError: the PDF is password-protected"),
        ("All jobs", f"{service.url}/")]
    assert pdf_parser.JOBS.settings_id == "pdf_parser"   # the same service URL setting as PDF Parser


def test_jobs_when_there_are_none(service):
    report = pdf_parser.JOBS.run({}, settings={"service_url": service.url})
    assert report.ok and report.result.title == "No PDFs parsed yet"


def sparse_pdf(tmp_path, mb):
    path = tmp_path / "big.pdf"
    with path.open("wb") as f:
        f.write(b"%PDF-1.7\n")
        f.truncate(mb * 2**20 + 1)                         # sparse: nothing that big is really written
    return path


def test_the_services_own_limit_is_checked_before_sending(service, tmp_path, monkeypatch):
    service.health = {**service.health, "max_upload_mb": 3}
    big = sparse_pdf(tmp_path, 3)
    monkeypatch.setattr(type(big), "read_bytes", lambda self: pytest.fail("read a file that's too big"))
    report = run(service, pdf=str(big))
    assert not report.ok and report.error == "big.pdf is 3 MB; the PDF parser service takes at most 3 MB."
    assert service.requests == [("GET", "/api/health")]   # asked for the limit; nothing sent


def test_the_limit_from_opening_the_job_is_used_without_asking_again(service, pdf):
    service.health = {**service.health, "max_upload_mb": 100}
    assert pdf_parser.PLUGIN.check_ready_online({"service_url": service.url}) == []
    service.requests.clear()
    report = run(service, pdf=str(pdf))
    assert report.ok and service.requests[0] == ("POST", "/api/jobs")


def test_an_older_service_without_a_limit_gets_the_fallback(service, tmp_path):
    report = run(service, pdf=str(sparse_pdf(tmp_path, pdf_parser.MAX_MB)))   # its health has no max_upload_mb
    assert report.error == f"big.pdf is {pdf_parser.MAX_MB} MB; the PDF parser service takes at most {pdf_parser.MAX_MB} MB."


def test_unreachable_shows_the_real_error_after_the_tailscale_hint(monkeypatch):
    from taskdeck.shared import service as service_mod
    monkeypatch.setattr(service_mod.tailscale, "why_unreachable", lambda url: "Tailscale is on, but it isn't answering")
    problems = pdf_parser.PLUGIN.check_ready_online({"service_url": "http://127.0.0.1:9"})
    message = problems[0].message
    assert message.startswith("Can't reach the PDF parser service: Tailscale is on, but it isn't answering. (")
    assert "127.0.0.1:9" in message                       # the actual failure, e.g. "Can't reach 127.0.0.1:9: …"


def test_a_slow_service_is_a_warning_not_a_block(tmp_path):
    import time as _time

    from taskdeck.shared import service as service_mod

    class Slow(http_server.BaseHTTPRequestHandler):
        def do_GET(self):
            _time.sleep(1)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    server = http_server.ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        health, problems = pdf_parser.SERVICE.health({"service_url": f"http://127.0.0.1:{server.server_port}"},
                                                     timeout=0.2)
    finally:
        server.shutdown()
    assert health is None and len(problems) == 1
    assert not problems[0].blocking and problems[0].fix == "recheck"
    assert problems[0].message == ("Couldn't confirm the PDF parser service is up: it didn't answer within 0.2 s. "
                                   "You can still run the job.")
    assert service_mod.HEALTH_TIMEOUT <= 10                # Nielsen's limit of attention (docs/DECISIONS.md)


def test_an_upload_the_service_hangs_up_on_says_so(tmp_path):
    """A service that refuses a large upload answers at once and closes; the phone, still sending, only sees a
    broken pipe or a reset. The message says what that means instead of guessing about Tailscale."""
    class Refuse(http_server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = b'{"error": "send one PDF of at most 200 MB"}'
            self.send_response(413)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True

        def log_message(self, *a):
            pass

    server = http_server.ThreadingHTTPServer(("127.0.0.1", 0), Refuse)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    settings = {"service_url": f"http://127.0.0.1:{server.server_port}"}
    try:
        with pytest.raises(pdf_parser.StepError) as big:
            pdf_parser.SERVICE.call(settings, "POST", "/api/jobs", files=[("pdf", "a.pdf", b"%PDF" + b"x" * (64 << 20))])
        with pytest.raises(pdf_parser.StepError) as small:
            pdf_parser.SERVICE.call(settings, "POST", "/api/jobs", files=[("pdf", "a.pdf", b"%PDF-1.7")])
    finally:
        server.shutdown()
    assert str(big.value).startswith("The PDF parser service closed the connection while the file was being sent: "
                                     "it most likely refused the upload (too big for it?), or restarted. (")
    assert str(small.value) == "send one PDF of at most 200 MB"          # small enough to get the real answer

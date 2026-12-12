"""Playlist recording job against a fake recommender screens service (recommender/src/recommender/screens/server.py)
on a local socket."""

import http.server as http_server
import json
import threading
import urllib.parse

import pytest

from taskdeck.core import Context, PluginRegistry
from taskdeck.jobs import playlist_recording as job

ITEMS = [{"position": 1, "title": "Latch", "subtitle": "Disclosure, Sam Smith", "frames": 4, "track_uri": None},
         {"position": 2, "title": "Midnight Static", "subtitle": "Amber Neon", "frames": 1, "track_uri": None}]
QUEUED = {"id": 7, "status": "queued", "file": "Screen_recording.mp4", "app": "spotify", "list_name": "Beast Mode",
          "step": "queued"}
DONE = {**QUEUED, "status": "done", "step": None, "capture_id": 3, "rows": 2, "frames_read": 120, "page": 55,
        "pages": 55, "warnings": ["no overlap with the previous frames at frame 40: rows may be missing there"],
        "tsv": "/api/jobs/7/tsv", "drive": "https://drive.google.com/file/d/abc/view", "items": ITEMS}
TSV = "position\ttitle\tsubtitle\ttrack_uri\tframes\tconfidence\treadings\n1\tLatch\tDisclosure, Sam Smith\t\t4\t95\t\n"


class FakeService:
    def __init__(self):
        self.requests, self.uploads, self.auth = [], [], []
        self.health = {"ok": True, "ffmpeg": True, "tesseract": True, "max_upload_mb": 2048, "apps": ["spotify"],
                       "token": True}
        self.statuses = [{**QUEUED, "status": "running", "step": "reading second 11 of 55", "page": 11, "pages": 55},
                         DONE]
        self.upload_answer = (202, QUEUED)
        fake = self

        class Handler(http_server.BaseHTTPRequestHandler):
            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def _handle(self, method):
                url = urllib.parse.urlsplit(self.path)
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                fake.requests.append((method, url.path))
                fake.auth.append(self.headers.get("Authorization"))
                content_type = "application/json"
                if method == "POST" and url.path == "/api/jobs":
                    fake.uploads.append((urllib.parse.parse_qs(url.query), self.headers["Content-Type"], body))
                    status, answer = fake.upload_answer
                elif url.path == "/api/health":
                    status, answer = 200, fake.health
                elif url.path == "/api/jobs/7":
                    status, answer = 200, fake.statuses.pop(0) if len(fake.statuses) > 1 else fake.statuses[0]
                elif url.path == "/api/jobs/7/tsv":
                    status, answer, content_type = 200, TSV, "text/tab-separated-values"
                else:
                    status, answer = 404, {"error": "not found"}
                data = answer.encode() if isinstance(answer, str) else json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", content_type)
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
    monkeypatch.setattr(job, "POLL_SECONDS", 0.01)
    fake = FakeService()
    yield fake
    fake.server.shutdown()


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "Screen_recording_20261212.mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(range(256)) * 4000)  # ~1 MB: sent in several reads
    return path


def run(service, ctx=None, **inputs):
    return job.PLUGIN.run(inputs, ctx=ctx, settings={"service_url": service.url, "token": "s3cret"})


def test_discovered():
    registry = PluginRegistry().discover()
    assert registry.get("playlist_recording") is job.PLUGIN and "playlist_recording" not in registry.errors


def test_sends_the_video_waits_and_saves_the_list(service, video):
    said = []
    ctx = Context({}, on_status=lambda text, fraction: said.append((text, fraction)))
    report = run(service, ctx, video=str(video), name="Beast Mode", app="spotify")
    assert report.ok, report.error
    assert service.requests == [("GET", "/api/health"), ("POST", "/api/jobs"), ("GET", "/api/jobs/7"),
                                ("GET", "/api/jobs/7"), ("GET", "/api/jobs/7/tsv")]
    assert set(service.auth) == {"Bearer s3cret"}
    params, content_type, body = service.uploads[0]
    assert params == {"file": [video.name], "app": ["spotify"], "name": ["Beast Mode"]}
    assert content_type == "video/mp4" and body == video.read_bytes()
    assert ("Workstation: reading second 11 of 55", 0.2) in said
    assert any(text.startswith("Sent ") for text, _ in said)

    saved = video.parent / "Beast Mode.tsv"
    assert saved.read_bytes() == TSV.encode()
    r = report.result
    assert r.title == "Beast Mode: 2 rows, 1 to check"
    assert ("TSV on the workstation", f"{service.url}/api/jobs/7/tsv") in r.rows
    assert ("Google Drive", "https://drive.google.com/file/d/abc/view") in r.rows
    assert r.table == [("1. Latch", "Disclosure, Sam Smith"), ("2. Midnight Static ?", "Amber Neon")]
    assert r.warning.startswith("no overlap")

    # Again: an earlier CSV is never overwritten.
    service.statuses = [DONE]
    assert run(service, video=str(video), name="Beast Mode").ok
    assert (video.parent / "Beast Mode (2).tsv").read_bytes() == TSV.encode()


def test_read_before_says_so(service, video):
    service.statuses = [{**DONE, "read_before": True, "warnings": [], "drive": None, "drive_error": "not signed in"}]
    report = run(service, video=str(video))
    assert report.ok and report.result.warning == ("This video was read before: this is that list. "
                                           "It wasn't copied to Google Drive: not signed in")


def test_failed_reading_is_the_error(service, video):
    service.statuses = [{**QUEUED, "status": "failed", "error": "ffprobe could not read it"}]
    report = run(service, video=str(video))
    assert not report.ok and report.error == f"{video.name} couldn't be read: ffprobe could not read it"


def test_refusals_come_back_in_words(service, video):
    service.upload_answer = (401, {"ok": False, "error": "wrong or missing token (RECOMMENDER_TOKEN on the workstation)"})
    report = run(service, video=str(video))
    assert not report.ok and report.error == "wrong or missing token (RECOMMENDER_TOKEN on the workstation)"


def test_checks_the_file_first(service, tmp_path, video):
    notes = tmp_path / "notes.txt"
    notes.write_text("hi")
    assert "isn't a video" in run(service, video=str(notes)).error
    service.health = {**service.health, "max_upload_mb": 0.5}  # not an int: the default limit applies
    assert run(service, video=str(video)).ok
    service.health = {**service.health, "max_upload_mb": 1}
    service.statuses = [DONE]
    video.write_bytes(b"x" * (2 * 2**20))
    assert run(service, video=str(video)).error == f"{video.name} is 2 MB; the service takes at most 1 MB."
    assert ("POST", "/api/jobs") not in service.requests[-1:]


def test_ready_checks(service):
    settings = {"service_url": service.url}
    problems = job.PLUGIN.check_ready_online(settings)
    assert [p.message for p in problems] == ["The service needs its token: paste RECOMMENDER_TOKEN in this job's "
                                             "settings (the tune icon)."]
    service.health = {**service.health, "tesseract": False, "token": False}
    assert "tesseract isn't installed" in job.PLUGIN.check_ready_online(settings)[0].message


def test_tsv_name():
    assert job.tsv_name('Road Trip: "Best"') == "Road Trip_ _Best_.tsv"
    assert job.tsv_name("...") == "list.tsv"

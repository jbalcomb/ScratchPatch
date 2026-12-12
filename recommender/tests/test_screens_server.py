import json
import shutil
import time
import urllib.error
import urllib.request

import pytest

from recommender.screens import server
from recommender.spotify.store import Store

needs_tools = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("tesseract")),
                                 reason="needs ffmpeg and tesseract")


class FakeDrive:
    def __init__(self):
        self.files = {}

    def put_tsv(self, name, text):
        self.files[name] = text
        return f"https://drive.example/{name}"


@pytest.fixture
def service(tmp_path):
    Store(tmp_path / "recommender.db").close()  # the tables, as the capture creates them
    screens = server.Screens(tmp_path / "recommender.db", tmp_path / "uploads", token="s3cret",
                             drive=FakeDrive()).start()
    httpd = server.serve(screens, port=0, max_upload_mb=200)
    import threading
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", screens
    httpd.shutdown()


def call(url, method="GET", body=None, token="s3cret", headers=None):
    req = urllib.request.Request(url, data=body, method=method, headers={**(headers or {})})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if "json" in resp.headers["Content-Type"] else raw.decode())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def test_safe_name():
    assert server.safe_name("../../etc/Road Trip?.mp4") == "Road Trip_.mp4"
    assert server.safe_name("") == "recording.mp4"


def test_health_needs_no_token_and_says_what_it_can_do(service):
    url, _ = service
    status, health = call(url + "/api/health", token=None)
    assert status == 200 and health["ok"] is True
    assert health["max_upload_mb"] == 200 and "spotify" in health["apps"] and health["token"] is True
    assert {"ffmpeg", "tesseract"} <= set(health) and health["drive"] is True


def test_jobs_need_the_token(service):
    url, _ = service
    status, answer = call(url + "/api/jobs", token="wrong")
    assert status == 401 and "token" in answer["error"]


def test_upload_refuses_what_it_cant_read(service):
    url, _ = service
    status, answer = call(url + "/api/jobs?file=notes.txt", "POST", b"hello")
    assert status == 400 and "isn't a video" in answer["error"]
    status, answer = call(url + "/api/jobs?file=a.mp4&app=netflix", "POST", b"x")
    assert status == 400 and "app must be" in answer["error"]


def test_a_video_that_isnt_one_fails_with_ffmpegs_reason(service):
    url, _ = service
    status, job = call(url + "/api/jobs?file=broken.mp4", "POST", b"not really a video")
    assert status == 202 and job["status"] == "queued" and job["list_name"] == "broken"
    job = wait(url, job["id"])
    assert job["status"] == "failed" and job["error"]


def wait(url, job_id, seconds=240):
    deadline = time.monotonic() + seconds
    while True:
        _, job = call(f"{url}/api/jobs/{job_id}")
        if job["status"] in ("done", "failed") or time.monotonic() > deadline:
            return job
        time.sleep(0.5)


@needs_tools
def test_end_to_end_upload_read_and_tsv(service, tmp_path):
    import screenfakes
    url, screens = service
    songs = screenfakes.tracks(24, seed=5)
    video = screenfakes.make_video(tmp_path / "mix.mp4", songs, screenfakes.tracks(3, seed=99), speed=1200, seed=5)
    data = video.read_bytes()
    status, job = call(url + "/api/jobs?file=Screen_recording_20261212.mp4&name=Road%20Trip%20Mix", "POST", data,
                       headers={"Content-Type": "video/mp4"})
    assert status == 202
    job = wait(url, job["id"])
    assert job["status"] == "done", job
    assert job["list_name"] == "Road Trip Mix" and job["rows"] == len(job["items"])
    assert job["pages"] > 0 and job["page"] == job["pages"]
    titles = [item["title"] for item in job["items"]]
    assert sum(1 for s in songs if s["title"] in titles) >= len(songs) - 2
    status, tsv_text = call(f"{url}{job['tsv']}")
    assert status == 200 and tsv_text.startswith("position\ttitle\tsubtitle")
    assert list((tmp_path / "uploads").glob("* Screen_recording_20261212.mp4"))
    assert job["drive"] == "https://drive.example/Road Trip Mix.tsv"
    assert screens.drive.files["Road Trip Mix.tsv"] == tsv_text

    # The same video again: not read twice, the earlier list comes back.
    _, again = call(url + "/api/jobs?file=again.mp4", "POST", data)
    again = wait(url, again["id"])
    assert again["status"] == "done" and again["read_before"] is True
    assert again["capture_id"] == job["capture_id"] and again["rows"] == job["rows"]
    _, listed = call(url + "/api/jobs")
    assert [j["id"] for j in listed["jobs"]] == [again["id"], job["id"]]


def test_an_unwritable_upload_folder_is_an_answer_not_a_cut_connection(service, tmp_path):
    url, screens = service
    blocker = tmp_path / "file"
    blocker.write_text("x")
    screens.upload_dir = blocker / "uploads"  # can't be made: its parent is a file
    status, answer = call(url + "/api/jobs?file=a.mp4", "POST", b"v" * (3 << 20))
    assert status == 500 and "can't save the video" in answer["error"]


def test_a_refused_upload_is_read_to_the_end_so_the_answer_arrives(service):
    url, _ = service
    status, answer = call(url + "/api/jobs?file=a.mp4", "POST", b"v" * (20 << 20), token="wrong")
    assert status == 401 and "token" in answer["error"]


def test_resumable_upload_carries_on_after_a_dropped_piece(service, tmp_path):
    import socket
    from urllib.parse import urlparse
    url, screens = service
    data = bytes(range(256)) * 4096  # 1 MB
    status, up = call(url + "/api/uploads?file=Screen_recording.mp4&name=Gym&size=" + str(len(data)), "POST", b"")
    assert status == 201 and up["received"] == 0 and up["size"] == len(data)
    base = f"{url}/api/uploads/{up['id']}"

    status, answer = call(base + "?offset=0", "PUT", data[:300_000])
    assert status == 200 and answer["received"] == 300_000
    status, answer = call(base + "?offset=0", "PUT", data[:10])  # a stale offset says where to carry on
    assert status == 409 and answer["received"] == 300_000

    # A piece cut off half way: what arrived is kept, and GET says where to carry on.
    host = urlparse(url)
    sock = socket.create_connection((host.hostname, host.port))
    piece = data[300_000:700_000]
    sock.sendall((f"PUT /api/uploads/{up['id']}?offset=300000 HTTP/1.1\r\nHost: x\r\n"
                  f"Authorization: Bearer s3cret\r\nContent-Length: {len(piece)}\r\n\r\n").encode() + piece[:150_000])
    time.sleep(0.3)
    sock.close()
    deadline = time.monotonic() + 10
    while True:
        status, state = call(base)
        if state["received"] == 450_000 or time.monotonic() > deadline:
            break
        time.sleep(0.1)
    assert status == 200 and state["received"] == 450_000

    status, early = call(base + "/finish", "POST", b"")
    assert status == 409 and early["received"] == 450_000
    status, answer = call(base + "?offset=450000", "PUT", data[450_000:])
    assert status == 200 and answer["received"] == len(data)
    status, job = call(base + "/finish", "POST", b"")
    assert status == 202 and job["list_name"] == "Gym" and job["status"] in ("queued", "running", "failed")
    saved = list((tmp_path / "uploads").glob("* Screen_recording.mp4"))
    assert len(saved) == 1 and saved[0].read_bytes() == data
    status, again = call(base + "/finish", "POST", b"")  # the phone missed the answer: same job, not a new one
    assert status == 202 and again["id"] == job["id"]
    assert call(base)[1]["received"] == len(data)


def test_resumable_upload_refuses_what_it_cant_read(service):
    url, _ = service
    status, answer = call(url + "/api/uploads?file=notes.txt&size=10", "POST", b"")
    assert status == 400 and "isn't a video" in answer["error"]
    status, answer = call(url + "/api/uploads?file=a.mp4&size=0", "POST", b"")
    assert status == 400
    status, answer = call(url + "/api/uploads/" + "0" * 32, token="s3cret")
    assert status == 404

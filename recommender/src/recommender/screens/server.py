"""The screens service: phone screen recordings in over HTTP, lists out.

A recording too big to send anywhere else goes from the phone (TaskDeck's "Playlist recording" job) to the
workstation over Tailscale; it's read here with the same pipeline as `screens import`, and only the list
(a few KB) goes back. Listens on 127.0.0.1:8101 only; Tailscale Serve on the workstation's
name is the way in (https://imustai.tailc54221.ts.net:8447).

When RECOMMENDER_TOKEN is set, every endpoint but /api/health needs it as `Authorization: Bearer <token>`
(or ?token=). Jobs are kept in memory: a restart forgets them, not the lists (those are in recommender.db)
or the videos (kept in $RECOMMENDER_HOME/screens/uploads/).

  GET  /api/health          {"ok", "ffmpeg", "tesseract", "max_upload_mb", "apps", "drive"}, no token
  POST /api/jobs?app=spotify&name=Road%20Trip&file=Screen_recording.mp4
                            the video as the raw body (Content-Length required) -> the job
  Resumable upload (what TaskDeck uses: a phone connection that drops only costs the piece in flight):
  POST /api/uploads?app=spotify&name=Road%20Trip&file=Screen_recording.mp4&size=<bytes>  -> {"id", "received": 0}
  PUT  /api/uploads/<id>?offset=<received>   the next piece as the raw body -> {"received"}; a wrong offset
                            is 409 with the right one in "received"
  GET  /api/uploads/<id>    {"received", "size"}: where to carry on after a dropped connection
  POST /api/uploads/<id>/finish   all of it there -> the job, as POST /api/jobs answers
  GET  /api/jobs            the latest jobs
  GET  /api/jobs/<id>       the job: status queued|running|done|failed, step, page/pages (seconds of video
                            read / its length), and when done: capture_id, list_name, rows, warnings, items,
                            and `drive` (the Google Drive copy's link) or `drive_error`
  GET  /api/jobs/<id>/tsv   the list as TSV (as `screens show --tsv`)
"""

import hmac
import itertools
import json
import logging
import queue
import re
import shutil
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from . import frames as frames_mod
from . import parsers, pipeline, store
from .frames import FrameError
from .ocr import OcrError

log = logging.getLogger(__name__)

DEFAULT_PORT = 8101
MAX_UPLOAD_MB = 2048   # a 5-minute 1080p recording is about 300 MB
KEEP_JOBS = 50
CHUNK = 1 << 20
READ_TIMEOUT = 60      # seconds a body may stall before the piece counts as dropped
_upload_locks = {}     # upload id -> lock: a retried piece waits for the dropped one's handler to let go
_upload_locks_guard = threading.Lock()


def _upload_lock(upload_id):
    with _upload_locks_guard:
        return _upload_locks.setdefault(upload_id, threading.Lock())


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_name(name):
    """A file name from the phone, made safe to put in a folder: no path, no odd characters."""
    name = Path(str(name or "")).name
    name = re.sub(r"[^\w.\- ()]+", "_", name).strip(" .")
    return name[:120] or "recording.mp4"


class Screens:
    """The jobs and the one worker that reads them, one video at a time (OCR uses every core it gets)."""

    def __init__(self, db_path, upload_dir, token="", drive=None):
        self.db_path = Path(db_path)
        self.drive = drive  # gdrive.Drive (or a stand-in), or None: then lists aren't copied to Google Drive
        self.upload_dir = Path(upload_dir)
        self.token = token or ""
        self.jobs = {}
        self.lock = threading.Lock()
        self.queue = queue.Queue()
        self.ids = itertools.count(1)
        self.worker = None

    def db(self):
        db = sqlite3.connect(self.db_path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def start(self):
        self.worker = threading.Thread(target=self._work, name="screens-worker", daemon=True)
        self.worker.start()
        return self

    # --- jobs ---

    def add(self, path, app, list_name):
        with self.lock:
            job_id = next(self.ids)
            job = {"id": job_id, "status": "queued", "file": path.name, "app": app,
                   "list_name": list_name or pipeline.list_name_from(path), "created": _now(), "step": "queued"}
            self.jobs[job_id] = job
            for old in sorted(self.jobs)[:-KEEP_JOBS]:
                if self.jobs[old]["status"] in ("done", "failed"):
                    del self.jobs[old]
        self.queue.put((job_id, path))
        return self.view(job_id)

    def view(self, job_id, items=False):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                return None
            out = {k: v for k, v in job.items() if not k.startswith("_")}
        if job["status"] == "done":
            out["tsv"] = f"/api/jobs/{job_id}/tsv"
            if items:
                db = self.db()
                try:
                    out["items"] = [{"position": r["position"], "title": r["title"], "subtitle": r["subtitle"],
                                     "frames": r["frames"], "track_uri": r["track_uri"]}
                                    for r in store.items(db, job["capture_id"])]
                finally:
                    db.close()
        return out

    def latest(self):
        with self.lock:
            ids = sorted(self.jobs, reverse=True)
        return [self.view(i) for i in ids]

    def tsv(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
        if not job or job["status"] != "done":
            return None
        db = self.db()
        try:
            return pipeline.to_tsv(db, job["capture_id"])
        finally:
            db.close()

    def _update(self, job_id, **changes):
        with self.lock:
            self.jobs[job_id].update(changes)

    def _work(self):
        while True:
            job_id, path = self.queue.get()
            try:
                self._read(job_id, path)
            except (FrameError, OcrError) as error:
                self._update(job_id, status="failed", error=str(error), step=None)
            except Exception as error:  # noqa: BLE001: one bad video mustn't stop the worker
                log.exception("reading %s failed", path)
                self._update(job_id, status="failed", error=f"{type(error).__name__}: {error}", step=None)

    def _read(self, job_id, path):
        job = self.jobs[job_id]
        self._update(job_id, status="running", step="checking the video", started=_now())
        _, _, duration = frames_mod.probe(path)
        duration = round(duration, 1)
        self._update(job_id, pages=duration, page=0)

        def frame_source(video, **options):
            for frame in frames_mod.sample(video, **options):
                self._update(job_id, page=round(frame.time, 1),
                             step=f"reading second {frame.time:.0f} of {duration:.0f}")
                yield frame

        db = self.db()
        try:
            store.ensure(db)
            previous = store.already_read(db, pipeline.sha256(path))
            if previous:
                self._share(job_id, db, previous["id"], previous["list_name"])
                self._update(job_id, status="done", step=None, page=duration, read_before=True,
                             capture_id=previous["id"], list_name=previous["list_name"],
                             rows=len(store.items(db, previous["id"])), warnings=[], finished=_now())
                return
            capture_id, rows, stats = pipeline.import_video(db, path, job["app"], list_name=job["list_name"],
                                                            frame_source=frame_source)
            self._share(job_id, db, capture_id, job["list_name"])
        finally:
            db.close()
        self._update(job_id, status="done", step=None, page=duration, capture_id=capture_id, rows=len(rows),
                     frames_read=stats["frames_read"], warnings=stats["warnings"],
                     stopped_at=stats["stopped_at"], finished=_now())
        log.info("%s: list %s, %d rows", path.name, capture_id, len(rows))


    def _share(self, job_id, db, capture_id, list_name):
        """Copy the list to Google Drive, when it's set up. A failure there is reported, never fatal."""
        if not self.drive:
            return
        from .. import gdrive
        self._update(job_id, step="copying to Google Drive")
        try:
            link = self.drive.put_tsv(gdrive.tsv_name(list_name), pipeline.to_tsv(db, capture_id))
            self._update(job_id, drive=link)
        except Exception as error:  # noqa: BLE001: the list is read and stored; only the copy failed
            log.warning("copying list %s to Google Drive failed: %s", capture_id, error)
            self._update(job_id, drive_error=str(error))


def tools():
    return {"ffmpeg": bool(shutil.which("ffmpeg") and shutil.which("ffprobe")),
            "tesseract": bool(shutil.which("tesseract"))}


def make_handler(screens, max_upload_mb=MAX_UPLOAD_MB):
    class Handler(BaseHTTPRequestHandler):
        server_version = "recommender-screens"
        protocol_version = "HTTP/1.1"  # keep-alive: the phone reuses its connection for every poll
        timeout = READ_TIMEOUT  # a dead phone connection frees its handler (and its upload's lock)

        def log_message(self, fmt, *args):
            log.debug("%s " + fmt, self.address_string(), *args)

        def _send(self, status, body, content_type="application/json", headers=None):
            data = body if isinstance(body, bytes) else (
                body.encode() if isinstance(body, str) else json.dumps(body).encode())
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            try:
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):  # the phone hung up first: nobody left to tell
                self.close_connection = True

        def _error(self, status, message):
            if status != 404 or self.command == "POST":
                log.warning("%s %s: %d %s", self.command, urlparse(self.path).path, status, message)
            self._send(status, {"ok": False, "error": message})

        def _authorized(self, query):
            if not screens.token:
                return True
            given = query.get("token", [])
            header = self.headers.get("Authorization", "")
            if header.startswith("Bearer "):
                given.append(header[7:].strip())
            return any(hmac.compare_digest(g.encode(), screens.token.encode()) for g in given)

        def _route(self, method):
            url = urlparse(self.path)
            query = parse_qs(url.query)
            path = url.path.rstrip("/") or "/"
            if method == "GET" and path == "/api/health":
                return self._send(200, {"ok": True, **tools(), "max_upload_mb": max_upload_mb, "drive": bool(screens.drive),
                                        "apps": sorted(parsers.PARSERS), "token": bool(screens.token)})
            if not self._authorized(query):
                self._drain()
                return self._error(401, "wrong or missing token (RECOMMENDER_TOKEN on the workstation)")
            if method == "POST" and path == "/api/jobs":
                return self.upload(query)
            if method == "POST" and path == "/api/uploads":
                return self.start_upload(query)
            match = re.fullmatch(r"/api/uploads/([0-9a-f]{32})(/finish)?", path)
            if match:
                upload_id, finish = match.groups()
                if method == "GET" and not finish:
                    return self.upload_state(upload_id)
                if method == "PUT" and not finish:
                    return self.put_piece(upload_id, query)
                if method == "POST" and finish:
                    return self.finish_upload(upload_id)
            if method == "GET" and path == "/api/jobs":
                return self._send(200, {"jobs": screens.latest()})
            match = re.fullmatch(r"/api/jobs/(\d+)(/tsv)?", path)
            if method == "GET" and match:
                job_id = int(match.group(1))
                if match.group(2):
                    text = screens.tsv(job_id)
                    if text is None:
                        return self._error(404, "no such list (yet)")
                    name = quote(f"{screens.view(job_id)['list_name']}.tsv")
                    return self._send(200, text, "text/tab-separated-values; charset=utf-8",
                                      {"Content-Disposition": f"attachment; filename*=UTF-8''{name}"})
                job = screens.view(job_id, items=True)
                return self._send(200, job) if job else self._error(404, "no such job (the service restarted?)")
            self._drain()
            return self._error(404, "not found")

        def _drain(self):
            """Read (and drop) a body we won't use, so the phone gets the answer instead of a cut connection (it
            can't read an answer until it has sent the whole video). One bigger than the limit closes instead."""
            length = int(self.headers.get("Content-Length") or 0)
            if length > max_upload_mb * CHUNK:
                self.close_connection = True
                return
            while length > 0:
                chunk = self.rfile.read(min(CHUNK, length))
                if not chunk:
                    break
                length -= len(chunk)

        def upload(self, query):
            app = (query.get("app") or ["spotify"])[0]
            if app not in parsers.PARSERS:
                self._drain()
                return self._error(400, f"app must be one of {', '.join(sorted(parsers.PARSERS))}, not {app!r}")
            try:
                length = int(self.headers.get("Content-Length") or "")
            except ValueError:
                self.close_connection = True
                return self._error(411, "send the video's size (Content-Length)")
            if length > max_upload_mb * CHUNK:
                self.close_connection = True
                return self._error(413, f"the video is {length / CHUNK:.0f} MB; the service takes at most "
                                        f"{max_upload_mb} MB")
            name = safe_name((query.get("file") or [""])[0])
            if Path(name).suffix.lower() not in pipeline.VIDEO_SUFFIXES:
                self._drain()
                return self._error(400, f"{name} isn't a video ({', '.join(sorted(pipeline.VIDEO_SUFFIXES))})")
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            target = screens.upload_dir / f"{stamp} {name}"
            partial = target.with_name(target.name + ".part")
            try:
                screens.upload_dir.mkdir(parents=True, exist_ok=True)
                out = open(partial, "wb")
            except OSError as error:
                self._drain()
                return self._error(500, f"the workstation can't save the video in {screens.upload_dir} "
                                        f"({error.strerror or error}); on the workstation: "
                                        "sudo chown -R $(id -u):$(id -g) ~/recommender")
            left = length
            with out:
                while left > 0:
                    chunk = self.rfile.read(min(CHUNK, left))
                    if not chunk:
                        break
                    out.write(chunk)
                    left -= len(chunk)
            if left:
                partial.unlink(missing_ok=True)
                self.close_connection = True
                return self._error(400, f"the upload stopped after {(length - left) / CHUNK:.0f} of "
                                        f"{length / CHUNK:.0f} MB")
            partial.replace(target)
            list_name = ((query.get("name") or [""])[0] or "").strip()[:200] or pipeline.list_name_from(name)
            job = screens.add(target, app, list_name)
            log.info("job %s: %s (%.1f MB, %s)", job["id"], name, length / CHUNK, app)
            return self._send(202, job)

        # --- resumable uploads: <uploads>/<id>.part and <id>.json, so they survive a restart ---

        def _check_upload(self, query, size):
            app = (query.get("app") or ["spotify"])[0]
            if app not in parsers.PARSERS:
                return None, f"app must be one of {', '.join(sorted(parsers.PARSERS))}, not {app!r}"
            name = safe_name((query.get("file") or [""])[0])
            if Path(name).suffix.lower() not in pipeline.VIDEO_SUFFIXES:
                return None, f"{name} isn't a video ({', '.join(sorted(pipeline.VIDEO_SUFFIXES))})"
            if not 0 < size <= max_upload_mb * CHUNK:
                return None, f"the video is {size / CHUNK:.0f} MB; the service takes 1 byte to {max_upload_mb} MB"
            list_name = ((query.get("name") or [""])[0] or "").strip()[:200] or pipeline.list_name_from(name)
            return {"app": app, "file": name, "list_name": list_name, "size": size}, None

        def _upload_paths(self, upload_id):
            return screens.upload_dir / f"{upload_id}.json", screens.upload_dir / f"{upload_id}.part"

        def _load_upload(self, upload_id):
            meta_path, part = self._upload_paths(upload_id)
            if not meta_path.exists():
                return None, part
            return json.loads(meta_path.read_text()), part

        def start_upload(self, query):
            self._drain()
            try:
                size = int((query.get("size") or [""])[0])
            except ValueError:
                return self._error(400, "send the video's size (size=<bytes>)")
            meta, problem = self._check_upload(query, size)
            if problem:
                return self._error(400, problem)
            upload_id = uuid.uuid4().hex
            meta_path, part = self._upload_paths(upload_id)
            try:
                screens.upload_dir.mkdir(parents=True, exist_ok=True)
                part.write_bytes(b"")
                meta_path.write_text(json.dumps({**meta, "created": _now()}))
            except OSError as error:
                return self._error(500, f"the workstation can't save the video in {screens.upload_dir} "
                                        f"({error.strerror or error}); on the workstation: "
                                        "sudo chown -R $(id -u):$(id -g) ~/recommender")
            log.info("upload %s: %s (%.1f MB, %s)", upload_id, meta["file"], size / CHUNK, meta["app"])
            return self._send(201, {"id": upload_id, "received": 0, "size": size})

        def upload_state(self, upload_id):
            lock = _upload_lock(upload_id)
            if not lock.acquire(timeout=READ_TIMEOUT + 30):
                return self._error(503, "the last piece is still arriving; ask again")
            try:
                meta, part = self._load_upload(upload_id)
                received = (meta["size"] if "job" in meta else part.stat().st_size) if meta else 0
            finally:
                lock.release()
            if meta is None:
                return self._error(404, "no such upload (start again)")
            return self._send(200, {"id": upload_id, "received": received, "size": meta["size"]})

        def put_piece(self, upload_id, query):
            lock = _upload_lock(upload_id)
            if not lock.acquire(timeout=READ_TIMEOUT + 30):
                self.close_connection = True
                return self._error(503, "the last piece is still arriving; ask where to carry on")
            try:
                return self._put_piece(upload_id, query)
            finally:
                lock.release()

        def _put_piece(self, upload_id, query):
            meta, part = self._load_upload(upload_id)
            if meta is None or "job" in meta:
                self._drain()
                return self._error(404, "no such upload (start again)")
            received = part.stat().st_size
            try:
                offset = int((query.get("offset") or [""])[0])
                length = int(self.headers.get("Content-Length") or "")
            except ValueError:
                self.close_connection = True
                return self._error(400, "send offset=<bytes received so far> and Content-Length")
            if offset != received or received + length > meta["size"]:
                self._drain()
                self._send(409, {"ok": False, "error": f"the workstation has {received} bytes, not {offset}",
                                 "received": received, "size": meta["size"]})
                return None
            left = length
            with open(part, "ab") as out:  # what arrives before a dropped connection is kept
                while left > 0:
                    try:
                        chunk = self.rfile.read(min(CHUNK, left))
                    except OSError:  # timed out or reset
                        break
                    if not chunk:
                        break
                    out.write(chunk)
                    left -= len(chunk)
            if left:
                self.close_connection = True
                log.info("upload %s: piece cut at %d of %d bytes", upload_id, received + length - left, meta["size"])
                return None  # the phone is gone; it asks GET /api/uploads/<id> where to carry on
            return self._send(200, {"id": upload_id, "received": received + length, "size": meta["size"]})

        def finish_upload(self, upload_id):
            self._drain()
            with _upload_lock(upload_id):
                return self._finish_upload(upload_id)

        def _finish_upload(self, upload_id):
            meta, part = self._load_upload(upload_id)
            if meta is None:
                return self._error(404, "no such upload (start again)")
            if "job" in meta:  # finished already; the phone missed the answer
                job = screens.view(meta["job"])
                return self._send(202, job) if job else self._error(404, "the job is gone (the service restarted?)")
            received = part.stat().st_size
            if received != meta["size"]:
                self._send(409, {"ok": False, "error": f"only {received} of {meta['size']} bytes arrived",
                                 "received": received, "size": meta["size"]})
                return None
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            target = screens.upload_dir / f"{stamp} {meta['file']}"
            part.replace(target)
            job = screens.add(target, meta["app"], meta["list_name"])
            self._upload_paths(upload_id)[0].write_text(json.dumps({**meta, "job": job["id"]}))
            log.info("job %s: %s (%.1f MB, %s)", job["id"], meta["file"], received / CHUNK, meta["app"])
            return self._send(202, job)

        def do_PUT(self):
            self._route("PUT")

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

    return Handler


def serve(screens, host="127.0.0.1", port=DEFAULT_PORT, max_upload_mb=MAX_UPLOAD_MB):
    server = ThreadingHTTPServer((host, port), make_handler(screens, max_upload_mb))
    server.daemon_threads = True
    log.info("screens service on http://%s:%d", host, server.server_address[1])
    return server

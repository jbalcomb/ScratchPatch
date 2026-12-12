"""Playlist recording: a screen recording of a Spotify (or YouTube) list goes from the phone to the
recommender's screens service on the AI Workstation (recommender/README.md, "Sending recordings from the
phone"), which reads it with ffmpeg and tesseract; the list comes back and is saved as a small TSV beside the
video. The video never has to fit an upload limit anywhere else. See docs/jobs/playlist_recording.md."""

from __future__ import annotations

import re
import urllib.parse
from pathlib import Path

from taskdeck.core import WIFI_ONLY, Field, JobPlugin, Pipeline, Problem, Result, Stage, StepError, default_data_dir, step
from taskdeck.shared import files, gdrive, http, service, steps

DEFAULT_URL = "https://imustai.tailc54221.ts.net:8447"  # Tailscale Serve on the AI Workstation, port 8447
VIDEO_EXTENSIONS = (".mp4", ".mov", ".mkv", ".webm", ".3gp", ".m4v")  # what the service reads
APPS = ("spotify", "youtube", "generic")
MAX_MB = 2048            # only for a service that doesn't report its own limit
UPLOAD_TIMEOUT = 600     # per read/write on the socket, not for the whole upload
PIECE_BYTES = 4 * 2**20  # a dropped connection costs at most this much
PIECE_TIMEOUT = 120
RETRIES = 8              # drops in a row (with backoff up to 30 s) before giving up
POLL_SECONDS = 2
WAIT_SECONDS = 30 * 60   # then the result says it's still reading
SHOWN = 500              # rows listed in the result; the TSV has them all

SERVICE = service.Service("recommender screens service", DEFAULT_URL, token_setting="token")
base_url = SERVICE.base_url


@step(Stage.VALIDATE, name="check service URL")
def service_configured(ctx):
    SERVICE.check_url(ctx.settings)


@step(Stage.VALIDATE)
def check_video(ctx):
    path = Path(str(ctx["video"])).expanduser()
    if path.suffix.lower() not in VIDEO_EXTENSIONS:
        raise StepError(f"{path.name} isn't a video the service reads ({', '.join(VIDEO_EXTENSIONS)}).")
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise StepError(f"Can't read {path}: {exc.strerror or exc}") from None
    if not size:
        raise StepError(f"{path.name} is empty.")
    health, _ = SERVICE.health(ctx.settings)
    limit = (health or {}).get("max_upload_mb")
    limit = limit if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else MAX_MB
    if size > limit * 2**20:
        raise StepError(f"{path.name} is {size / 2**20:.0f} MB; the service takes at most {limit} MB.")
    ctx["path"], ctx["size"] = path, size


@step(Stage.EXECUTE, name="send video")
def send_video(ctx):
    """The video goes in pieces (POST /api/uploads, then PUT each piece at the offset the workstation has):
    when the phone's connection drops, which a long upload over mobile data or a Wi-Fi handover does, only the
    piece in flight is lost. The job asks the workstation where it got to and carries on from there."""
    path, size = ctx["path"], ctx["size"]
    total = files.human_size(size)
    params = {"file": path.name, "app": ctx.get("app") or "spotify",
              "name": str(ctx.get("name") or "").strip() or None}
    resp = _send(ctx, "POST", "/api/uploads", params={**params, "size": size})
    if resp.status == 404:  # a service from before resumable uploads: the whole video in one request
        return _send_whole(ctx, params)
    upload = _answer(ctx, resp, "/api/uploads")
    base = f"/api/uploads/{upload['id']}"
    received: int | None = int(upload.get("received") or 0)
    failures = 0
    with open(path, "rb") as video:
        while received is None or received < size:
            ctx.check_cancelled()
            try:
                if received is None:  # after a drop: where did the workstation get to?
                    received = int(_answer(ctx, _send(ctx, "GET", base, timeout=PIECE_TIMEOUT), base)["received"])
                    continue
                start = received
                video.seek(start)
                def on_sent(sent, start=start):
                    ctx.check_cancelled()
                    ctx.status(f"Sent {files.human_size(start + sent)} of {total}", start + sent, size)

                piece = gdrive.Piece(video.read(PIECE_BYTES), on_sent)
                resp = _send(ctx, "PUT", base, params={"offset": start}, body=piece, timeout=PIECE_TIMEOUT)
            except http.HttpError as exc:
                failures += 1
                if failures > RETRIES:
                    raise StepError(f"The connection kept dropping ({failures} times in a row); "
                                    f"{files.human_size(received or 0)} of {total} got there. Read list again to "
                                    f"start over. ({SERVICE._error(exc, SERVICE.base_url(ctx.settings) + base)})"
                                    ) from None
                wait = min(2 ** failures, 30)
                ctx.status(f"Connection dropped; trying again in {wait} s ({failures} of {RETRIES})", received or 0, size)
                ctx.sleep(wait)
                received = None
                continue
            answer = resp.json() if isinstance(resp.json(), dict) else {}
            if resp.status == 409 and "received" in answer:  # it has more (or less) than we thought
                received = int(answer["received"])
                continue
            received = int(_answer(ctx, resp, base)["received"])
            failures = 0
    for attempt in range(RETRIES + 1):
        try:
            resp = _send(ctx, "POST", base + "/finish", timeout=60)
            break
        except http.HttpError as exc:  # finishing twice is fine: the workstation answers with the same job
            if attempt == RETRIES:
                raise StepError(SERVICE._error(exc, SERVICE.base_url(ctx.settings) + base)) from None
            ctx.sleep(min(2 ** (attempt + 1), 30))
    ctx["job"] = _answer(ctx, resp, base + "/finish")


def _send_whole(ctx, params):
    path, size = ctx["path"], ctx["size"]
    total = files.human_size(size)

    def on_sent(sent):
        ctx.check_cancelled()
        ctx.status(f"Sent {files.human_size(sent)} of {total}", sent, size)

    with service.FileBody(str(path), on_sent) as body:
        ctx["job"] = SERVICE.send_file(ctx.settings, "/api/jobs", body, params=params,
                                       content_type=_mime(path), timeout=UPLOAD_TIMEOUT)


def _send(ctx, method, path, *, params=None, body=None, timeout=30):
    """One request to the service -> http.Response (any status). A network failure raises http.HttpError."""
    url = SERVICE.base_url(ctx.settings) + path
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    headers = {**SERVICE.headers(ctx.settings), "Accept": "application/json"}
    if body is not None:
        headers.update({"Content-Type": "application/octet-stream", "Content-Length": str(len(body))})
    elif method in ("POST", "PUT"):
        headers["Content-Length"] = "0"
    return http.send(method, url, body=body, headers=headers, timeout=timeout)


def _answer(ctx, resp, path):
    """The service's JSON object, or a StepError in its words."""
    data = resp.json()
    if resp.status >= 400:
        exc = http.HttpError(f"HTTP {resp.status}", resp.status, resp.body.decode("utf-8", errors="replace"))
        raise StepError(SERVICE._error(exc, SERVICE.base_url(ctx.settings) + path))
    if not isinstance(data, dict):
        raise StepError(f"{SERVICE.base_url(ctx.settings)} didn't answer like the {SERVICE.name}. Check the service URL.")
    return data


@step(Stage.EXECUTE, name="wait for reading")
def wait_for_reading(ctx):
    """The service reads the video (about a second of work per second of video); Cancel stops the wait, the
    service carries on and the list still lands in its store."""
    ctx["job"] = steps.wait_for_job(
        ctx, ctx["job"], lambda job: SERVICE.call(ctx.settings, "GET", f"/api/jobs/{job['id']}"),
        wait_seconds=WAIT_SECONDS, poll_seconds=POLL_SECONDS, label="Workstation")


@step(Stage.EXECUTE, name="save TSV")
def save_tsv(ctx):
    job = ctx["job"]
    if job.get("status") != "done":
        return
    data = SERVICE.fetch(ctx.settings, f"/api/jobs/{job['id']}/tsv", timeout=60)
    name = tsv_name(job.get("list_name") or ctx["path"].stem)
    for folder in (ctx["path"].parent, Path(default_data_dir()) / "playlist_recording"):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            target = free_path(folder, name)
            target.write_bytes(data)
        except OSError:
            continue
        ctx["tsv_path"] = target
        return


@step(Stage.PRESENT)
def show_result(ctx):
    job, settings = ctx["job"], ctx.settings
    name = job.get("list_name") or ctx["path"].stem
    if job.get("status") == "failed":
        raise StepError(f"{ctx['path'].name} couldn't be read: {job.get('error') or 'no reason given'}")
    if job.get("status") != "done":
        where = f" ({job['step']})" if job.get("step") else ""
        ctx.result = Result(title=f"{name}: still reading{where}", rows=[("Job", str(job.get("id")))],
                            text="The workstation carries on; the list goes into its store when it's done "
                                 "(python -m recommender screens list).")
        return
    items = job.get("items") or []
    rows = [("Rows", str(job.get("rows", len(items))))]
    if job.get("frames_read"):
        rows.append(("Frames read", str(job["frames_read"])))
    if ctx.get("tsv_path"):
        rows.append(("TSV", files.display_path(ctx["tsv_path"])))
    if job.get("drive"):
        rows.append(("Google Drive", str(job["drive"])))
    rows.append(("TSV on the workstation", base_url(settings) + str(job.get("tsv") or "")))
    once = sum(1 for item in items if item.get("frames") == 1)
    warnings = list(job.get("warnings") or [])
    if job.get("read_before"):
        warnings.insert(0, "This video was read before: this is that list.")
    if not ctx.get("tsv_path"):
        warnings.append("The TSV couldn't be saved on the phone; the link above has it.")
    if job.get("drive_error"):
        warnings.append(f"It wasn't copied to Google Drive: {job['drive_error']}")
    table = [(f"{item.get('position')}. {item.get('title') or ''}" + (" ?" if item.get("frames") == 1 else ""),
              item.get("subtitle") or "") for item in items[:SHOWN]]
    ctx.result = Result(title=f"{name}: {job.get('rows', len(items))} rows" + (f", {once} to check" if once else ""),
                        rows=rows, table_title="List (? = read in one frame only)" if once else "List",
                        table=table, warning=" ".join(warnings) or None)


def tsv_name(list_name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", list_name).strip(" .")[:100]
    return f"{name or 'list'}.tsv"


def free_path(folder: Path, name: str) -> Path:
    """folder/name, or "Mix (2).tsv", "Mix (3).tsv"... whichever doesn't exist yet: an earlier TSV is never
    overwritten."""
    target, n = folder / name, 2
    while target.exists():
        target, n = folder / f"{Path(name).stem} ({n}){Path(name).suffix}", n + 1
    return target


def _mime(path: Path) -> str:
    return {".mov": "video/quicktime", ".mkv": "video/x-matroska", ".webm": "video/webm",
            ".3gp": "video/3gpp"}.get(path.suffix.lower(), "video/mp4")


class PlaylistRecording(JobPlugin):
    id = "playlist_recording"
    title = "Playlist recording"
    description = ("Send a screen recording of a Spotify or YouTube list to the AI Workstation, which reads the "
                   "songs off it; get the list back as a TSV beside the video (and in Google Drive, when the workstation has it set up). No size limit to fit.")
    category = "Capture"
    icon = "QUEUE_MUSIC"
    tags = ("spotify", "youtube", "playlist", "screen", "recording", "video", "ocr", "songs", "list", "tsv", "drive",
            "recommender", "tracks")
    fields = (
        Field.file("video", "Screen recording", required=True, extensions=VIDEO_EXTENSIONS,
                   help="Browse to the recording (Android saves them in Movies or DCIM/Screen recordings)."),
        Field.text("name", "List name", help="e.g. Road Trip Mix. Blank: the video's file name."),
        Field.choice("app", "App", APPS, help="Whose screen it is: spotify (title, artist), youtube (title, "
                                               "channel) or generic (first line, the rest)."),
    )
    settings = (
        Field.text("service_url", "Screens service URL", required=True, default=DEFAULT_URL,
                   help="The workstation's address for the screens service (recommender/README.md)."),
        Field.text("token", "Token", secret=True, credential="recommender_token",
                   help="RECOMMENDER_TOKEN from ~/.config/secrets.env on the workstation."),
        WIFI_ONLY,
    )
    run_label = "Read list"

    def clean_settings(self, values):
        url = str(values.get("service_url") or "").strip().rstrip("/")
        if url and "://" not in url:
            url = "https://" + url
        return {**values, "service_url": url}

    def check_ready(self, settings):
        return super().check_ready(settings) + (SERVICE.url_problems(settings) if base_url(settings) else [])

    def check_ready_online(self, settings):
        health, problems = SERVICE.health(settings)
        if problems:
            return problems
        missing = [tool for tool in ("ffmpeg", "tesseract") if health.get(tool) is False]
        if missing:
            problems.append(Problem(f"{' and '.join(missing)} isn't installed on the service: it can't read videos "
                                    f"(rebuild the recommender image).", fix="recheck"))
        if health.get("token") and not str(settings.get("token") or "").strip():
            problems.append(Problem("The service needs its token: paste RECOMMENDER_TOKEN in this job's settings "
                                    "(the tune icon).", fix="recheck"))
        return problems

    def build_pipeline(self):
        return Pipeline([service_configured, check_video, send_video, wait_for_reading, save_tsv, show_result])


PLUGIN = PlaylistRecording()

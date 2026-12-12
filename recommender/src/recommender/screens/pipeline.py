"""One screen recording -> one list: frames, OCR, rows, stitching, store."""

import csv
import hashlib
import io
import json
import logging
import os
from datetime import datetime, timezone
from collections import Counter
from pathlib import Path
from statistics import median

from . import frames as frames_mod
from . import layout, ocr, parsers, store
from .stitch import Stitcher

log = logging.getLogger(__name__)

VIDEO_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".3gp", ".m4v"}

# Fractions of the screen height to read. Above: status bar and the app's top bar. Below: Spotify's
# mini player, the app's tab bar and Android's navigation bar. Both are fixed while the list scrolls, so
# reading them would add the same "row" to every frame.
CROPS = {"spotify": (0.10, 0.80), "youtube": (0.12, 0.86), "generic": (0.08, 0.88)}


def read_video(path, service, *, fps=3.0, dense_fps=12.0, crop=None, frame_source=None, read_lines=None):
    """Returns (rows, stats). rows: [(Item, stitch.Row)] in list order.

    Frames are decoded `dense_fps` times a second but read (OCR) only `fps` times a second while the
    scroll is calm. When a frame reads badly (motion blur: far fewer rows than usual, or low confidence)
    or doesn't overlap the list so far (a fast swipe), the frames decoded since the last one read are
    read too, so a fling costs a few extra OCR runs instead of missing rows. Badly read frames add
    nothing.

    frame_source and read_lines are for tests: stand-ins for frames.sample and ocr.read_lines.
    """
    parse = parsers.PARSERS[service]
    stop_text = parsers.STOPS.get(service)
    frame_source = frame_source or frames_mod.sample
    read_lines = read_lines or ocr.read_lines
    stitcher = Stitcher()
    stats = {"frames_read": 0, "frames_sampled": 0, "frames_dropped": 0, "stopped_at": None, "warnings": []}
    counts = []          # rows in recent good frames: what "usual" means
    pending = []         # frames decoded but not read since the last frame read
    last_read = None

    def read(frame):
        stats["frames_read"] += 1
        lines = read_lines(frame)
        stop = next((line for line in lines if stop_text and stop_text.match(line.text.strip())), None)
        if stop:
            lines = [line for line in lines if line.bottom < stop.top]
        items = parse(layout.blocks(lines, frame.width, stop.top if stop else frame.height))
        log.debug("frame %d (%.1fs): %d rows", frame.index, frame.time, len(items))
        return items, stop is not None

    def good(items, stop):
        if stop:
            return True
        if not items:
            return False
        usual = median(counts[-10:]) if counts else len(items)
        return len(items) >= 0.5 * usual and sum(i.conf for i in items) / len(items) >= 80

    def take(frame, items, stop):
        if good(items, stop):
            if not stop:
                counts.append(len(items))
            stitcher.add_frame(items, frame.index)
        else:
            stats["frames_dropped"] += 1

    for frame in frame_source(path, fps=dense_fps, crop=crop or CROPS.get(service, CROPS["generic"])):
        stats["frames_sampled"] = frame.index + 1
        if last_read is not None and frame.time - last_read < 1 / fps - 1e-6:
            pending.append(frame)
            continue
        last_read = frame.time
        items, stop = read(frame)
        if pending and not (good(items, stop) and stitcher.overlaps(items)):
            for extra in pending:
                extra_items, extra_stop = read(extra)
                take(extra, extra_items, extra_stop)
                if extra_stop:
                    stop, items = True, []
                    break
        pending = []
        if items:
            take(frame, items, stop)
        elif not stop:
            stats["frames_dropped"] += 1
        if stop:
            stats["stopped_at"] = round(frame.time, 1)
            break
    rows = drop_echoes(drop_swapped(stitcher.result()))
    for frame in stitcher.gaps:
        stats["warnings"].append(f"no overlap with the previous frames at frame {frame}: "
                                 "rows may be missing there (scrolled too fast?)")
    once = sum(1 for _, row in rows if len(row.frames) == 1)
    if once:
        stats["warnings"].append(f"{once} rows were read in only one frame: worth a look")
    return rows, stats


def drop_swapped(rows):
    """Drop rows read once whose title is another row's artist ("The Faint — eee"): a blurred frame
    that paired one row's artist line with the next row's title."""
    from .stitch import normal
    subtitles = Counter(normal(item.subtitle) for item, _ in rows)
    return [(item, row) for item, row in rows
            if not (len(row.frames) == 1 and subtitles[normal(item.title)] >= 2)]


def drop_echoes(rows, reach=12):
    """Drop rows read in only one frame that repeat a nearby row read in several: same artist, a
    title that's the same or a garbled copy of it. A frame that couldn't be lined up (a fast swipe)
    is appended whole, so its rows show up twice, once from it and once from the frames after."""
    from difflib import SequenceMatcher
    from .stitch import normal
    keys = [(normal(item.title), normal(item.subtitle), len(row.frames)) for item, row in rows]
    keep = []
    for k, (title, sub, frames) in enumerate(keys):
        echo = frames == 1 and any(
            keys[q][2] > 1 and keys[q][1] == sub and SequenceMatcher(None, title, keys[q][0]).ratio() >= 0.4
            for q in range(max(0, k - reach), min(len(keys), k + reach + 1)) if q != k)
        if not echo:
            keep.append(rows[k])
    return keep


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def videos(path):
    path = Path(path)
    if path.is_dir():
        return sorted(p for p in path.iterdir() if p.suffix.lower() in VIDEO_SUFFIXES)
    return [path]


def import_video(db, path, service, *, list_name=None, again=False, **options):
    """Read a video into the store. Returns (capture_id, rows, stats), or None if it was read before."""
    store.ensure(db)
    path = Path(path)
    digest = sha256(path)
    previous = store.already_read(db, digest)
    if previous and not again:
        log.info("%s was read before (capture %s, %s); skipping", path.name, previous["id"], previous["list_name"])
        return None
    rows, stats = read_video(path, service, **options)
    capture = {"service": service, "list_name": list_name or list_name_from(path), "video": path.name,
               "sha256": digest, "frames_sampled": stats["frames_sampled"], "frames_read": stats["frames_read"],
               "recorded_at": datetime.fromtimestamp(os.path.getmtime(path), timezone.utc).isoformat(),
               "warnings": stats["warnings"]}
    capture_id = store.save(db, capture, rows)
    db.commit()
    return capture_id, rows, stats


def list_name_from(path):
    """'Workout.mp4' -> 'Workout'. Android's recorder names files like 'Screen_Recording_20261212-…';
    those keep the name, so pass --name for them."""
    return Path(path).stem.replace("_", " ").strip()


def to_tsv(db, capture_id):
    """The list as TSV (tab-separated, one row per line)."""
    out = io.StringIO()
    writer = csv.writer(out, delimiter="\t", lineterminator="\n")
    writer.writerow(["position", "title", "subtitle", "track_uri", "frames", "confidence", "readings"])
    for row in store.items(db, capture_id):
        writer.writerow([row["position"], row["title"], row["subtitle"], row["track_uri"] or "", row["frames"],
                         row["confidence"], " || ".join(json.loads(row["readings"] or "[]"))])
    return out.getvalue()

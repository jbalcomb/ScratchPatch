"""How small can a screen recording get and still read the same? (`screens compress-test`)

For each recording: read the original (the reference list), then make smaller copies with ffmpeg (other
codecs, compression levels, frame rates and widths, always grayscale and without sound, since reading uses
neither colour nor sound), read each copy the same way, and compare its list with the reference row by row.
Nothing is written to the database.

Also measured: keeping only the frames the reader can use (cropped, grayscale, a frame only when the screen
changed), as lossless PNG. Those read exactly like the original by construction, so only their size is new.

A variant is "same" for a recording when its list matches the reference exactly: no row missing, extra or
read differently. The smallest variant that is the same for every recording is the answer; one step bigger
leaves a margin.
"""

import csv
import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from . import frames as frames_mod
from . import pipeline
from .stitch import normal

ENCODERS = {  # codec -> encoders to try, in order, and their arguments around the quality number
    "h264": [("libx264", ["-preset", "medium", "-crf", "{q}"])],
    "h265": [("libx265", ["-preset", "medium", "-crf", "{q}", "-x265-params", "log-level=error", "-tag:v", "hvc1"])],
    "av1": [("libsvtav1", ["-preset", "8", "-crf", "{q}"]),
            ("libaom-av1", ["-cpu-used", "6", "-row-mt", "1", "-crf", "{q}", "-b:v", "0"])],
}


@dataclass(frozen=True)
class Variant:
    codec: str      # h264, h265 or av1
    crf: int        # the encoder's quality number: higher = smaller and worse (h264/h265 0-51, av1 0-63)
    fps: float      # frames per second kept; 0 = as recorded
    width: int      # pixels; 0 = as recorded

    @property
    def name(self):
        return (f"{self.codec} crf {self.crf}, {f'{self.fps:g} fps' if self.fps else 'all frames'}, "
                f"{f'{self.width} wide' if self.width else 'full width'}")

    @classmethod
    def parse(cls, spec):
        """'h265:28:12:1080' (codec:crf:fps:width; fps or width 0 = keep)."""
        parts = spec.strip().split(":")
        if len(parts) != 4 or parts[0] not in ENCODERS:
            raise ValueError(f"not a variant: {spec!r} (codec:crf:fps:width, codec one of {', '.join(ENCODERS)})")
        return cls(parts[0], int(parts[1]), float(parts[2]), int(parts[3]))

    def filters(self):
        steps = [f"fps={self.fps:g}"] if self.fps else []
        if self.width:
            steps.append(f"scale={self.width}:-2")
        # Gray, then back to 4:2:0 for players and encoders that want it: the colour planes are flat
        # and cost next to nothing.
        return ",".join(steps + ["format=gray", "format=yuv420p"])


# Frame rate first (fast scrolls are what fewer frames would break; the reader decodes 12 a second), then
# compression at 12 fps, then the other codecs and a smaller width.
DEFAULT_VARIANTS = [Variant("h265", 28, fps, 1080) for fps in (0, 15, 12, 8, 6)] + \
    [Variant("h265", crf, 12, 1080) for crf in (24, 32, 36, 40)] + \
    [Variant("av1", crf, 12, 1080) for crf in (35, 45, 55)] + \
    [Variant("h264", crf, 12, 1080) for crf in (28, 34)] + \
    [Variant("h265", 28, 12, 720)]


def available_encoders():
    try:
        out = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, check=False).stdout
    except FileNotFoundError as error:
        raise frames_mod.FrameError("ffmpeg not found: install ffmpeg") from error
    return {line.split()[1] for line in out.splitlines() if len(line.split()) > 1 and line.startswith(" V")}


def encoder_for(variant, available):
    for name, args in ENCODERS[variant.codec]:
        if name in available:
            return name, [a.format(q=variant.crf) for a in args]
    return None


def encode(source, target, variant, available):
    found = encoder_for(variant, available)
    if not found:
        raise frames_mod.FrameError(f"no {variant.codec} encoder in this ffmpeg")
    name, args = found
    command = ["ffmpeg", "-v", "error", "-y", "-i", str(source), "-an", "-vf", variant.filters(),
               "-c:v", name, *args, str(target)]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise frames_mod.FrameError(f"ffmpeg ({name}) failed: {done.stderr.strip()[-300:]}")
    return target


def frames_size(video, service, *, dense_fps=12.0, folder):
    """(bytes, frames) to keep only the frames the reader can use: cropped, gray, only when the screen changed,
    as PNG files in ``folder`` (ffmpeg's encoder, best predictor per row)."""
    crop = pipeline.CROPS.get(service, pipeline.CROPS["generic"])
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    writer = None
    count = 0
    try:
        for frame in frames_mod.sample(video, fps=dense_fps, crop=crop):
            if writer is None:
                writer = subprocess.Popen(
                    ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray",
                     "-s", f"{frame.width}x{frame.height}", "-i", "-", "-c:v", "png", "-pred", "mixed",
                     "-compression_level", "9", str(folder / "%05d.png")], stdin=subprocess.PIPE)
            writer.stdin.write(frame.pixels)
            count += 1
    finally:
        if writer:
            writer.stdin.close()
            writer.wait()
    return sum(p.stat().st_size for p in folder.glob("*.png")), count


def compare(reference, rows):
    """How a list read from a copy differs from the reference list, row by row (in list order)."""
    key = lambda item: (normal(item.title), normal(item.subtitle))
    ref, got = [key(i) for i, _ in reference], [key(i) for i, _ in rows]
    out = {"same": 0, "changed": 0, "missing": 0, "extra": 0, "examples": []}
    for op, a0, a1, b0, b1 in SequenceMatcher(None, ref, got, autojunk=False).get_opcodes():
        if op == "equal":
            out["same"] += a1 - a0
            continue
        pairs = min(a1 - a0, b1 - b0) if op == "replace" else 0
        out["changed"] += pairs
        out["missing"] += (a1 - a0) - pairs
        out["extra"] += (b1 - b0) - pairs
        for k in range(pairs):
            if len(out["examples"]) < 3:
                was, now = reference[a0 + k][0], rows[b0 + k][0]
                out["examples"].append(f"{was.title} — {was.subtitle}  →  {now.title} — {now.subtitle}")
        for k in range(pairs, a1 - a0):
            if len(out["examples"]) < 3:
                was = reference[a0 + k][0]
                out["examples"].append(f"missing: {was.title} — {was.subtitle}")
    out["identical"] = out["changed"] == out["missing"] == out["extra"] == 0
    return out


def _summary(rows, stats, seconds):
    conf = sum(item.conf for item, _ in rows) / len(rows) if rows else 0.0
    gaps = sum(1 for w in stats["warnings"] if w.startswith("no overlap"))
    return {"rows": len(rows), "conf": round(conf, 1), "frames_read": stats["frames_read"], "gaps": gaps,
            "seconds": round(seconds, 1)}


def test_video(video, service, variants, *, workdir, available, jobs=1, read=None, log=print, **options):
    """Read the original and every variant of one video. Returns a dict with "original" and "variants"."""
    read = read or pipeline.read_video
    video = Path(video)
    _, _, duration = frames_mod.probe(video)
    started = time.monotonic()
    reference, stats = read(video, service, **options)
    original = {"size": video.stat().st_size, "duration": duration,
                **_summary(reference, stats, time.monotonic() - started)}
    log(f"{video.name}: {original['size'] / 1e6:.1f} MB, {duration:.0f} s, {original['rows']} rows "
        f"(confidence {original['conf']})")

    def one(variant):
        target = Path(workdir) / f"{video.stem} - {variant.name.replace(',', '').replace(' ', '_')}.mp4"
        try:
            encode(video, target, variant, available)
            started = time.monotonic()
            rows, stats = read(target, service, **options)
        except frames_mod.FrameError as error:
            return {"variant": variant, "error": str(error)}
        result = {"variant": variant, "size": target.stat().st_size,
                  **_summary(rows, stats, time.monotonic() - started), **compare(reference, rows)}
        log(f"  {variant.name}: {result['size'] / 1e6:.2f} MB, "
            f"{'same' if result['identical'] else _differences(result)}")
        return result

    with ThreadPoolExecutor(max(1, jobs)) as pool:
        results = list(pool.map(one, variants))
    frame_folder = Path(workdir) / f"{video.stem} - frames"
    size, count = frames_size(video, service, dense_fps=options.get("dense_fps", 12.0), folder=frame_folder)
    frames_result = {"size": size, "count": count}
    log(f"  frames only (PNG): {size / 1e6:.2f} MB in {count} frames")
    return {"video": video.name, "original": original, "variants": results, "frames": frames_result}


def _differences(result):
    parts = [f"{result[k]} {k}" for k in ("changed", "missing", "extra") if result[k]]
    return ", ".join(parts)


def report(tests, variants):
    """The summary across recordings, as lines of text."""
    lines = []
    for test in tests:
        o = test["original"]
        lines.append("")
        lines.append(f"{test['video']}  ({o['size'] / 1e6:.1f} MB, {o['duration']:.0f} s, {o['rows']} rows, "
                     f"confidence {o['conf']})")
        lines.append(f"  {'variant':<44} {'MB':>7} {'size':>6}  {'conf':>5}  result")
        for r in test["variants"]:
            if "error" in r:
                lines.append(f"  {r['variant'].name:<44} {'':>7} {'':>6}  {'':>5}  error: {r['error']}")
                continue
            verdict = "same" if r["identical"] else _differences(r)
            lines.append(f"  {r['variant'].name:<44} {r['size'] / 1e6:>7.2f} {r['size'] / o['size']:>6.1%}  "
                         f"{r['conf']:>5}  {verdict}")
            for example in r["examples"]:
                lines.append(f"      {example}")
        f = test["frames"]
        lines.append(f"  {'frames only, lossless PNG':<44} {f['size'] / 1e6:>7.2f} {f['size'] / o['size']:>6.1%}  "
                     f"{'':>5}  same (by construction), {f['count']} frames")

    total = sum(t["original"]["size"] for t in tests)
    minutes = sum(t["original"]["duration"] for t in tests) / 60 or 1
    recordings = "1 recording" if len(tests) == 1 else f"all {len(tests)} recordings"
    lines += ["", f"{recordings.capitalize()}: {total / 1e6:.1f} MB of originals, {total / 1e6 / minutes:.1f} MB per minute",
              f"  {'variant':<44} {'MB/min':>7} {'size':>6}  same in"]
    ranked = []
    for v in variants:
        results = [r for t in tests for r in t["variants"] if r["variant"] == v and "error" not in r]
        if len(results) != len(tests):
            continue
        size = sum(r["size"] for r in results)
        same = sum(1 for r in results if r["identical"])
        ranked.append((size, v, same))
        lines.append(f"  {v.name:<44} {size / 1e6 / minutes:>7.2f} {size / total:>6.1%}  {same}/{len(tests)}")
    frames_total = sum(t["frames"]["size"] for t in tests)
    lines.append(f"  {'frames only, lossless PNG':<44} {frames_total / 1e6 / minutes:>7.2f} "
                 f"{frames_total / total:>6.1%}  {len(tests)}/{len(tests)}")
    passing = sorted((size, v.name) for size, v, same in ranked if same == len(tests))
    lines.append("")
    if passing:
        lines.append(f"Smallest that reads the same in every recording: {passing[0][1]} "
                     f"({passing[0][0] / total:.1%} of the originals).")
        if len(passing) > 1:
            lines.append(f"One step bigger, for a margin: {passing[1][1]} ({passing[1][0] / total:.1%}).")
    else:
        lines.append("No video variant read the same in every recording.")
    if frames_total and (not passing or frames_total < passing[0][0]):
        lines.append(f"Keeping only the frames is smaller still ({frames_total / total:.1%}) and reads the same, "
                     "but only with today's crop and width.")
    return lines


def write_csv(tests, path):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["video", "variant", "codec", "crf", "fps", "width", "bytes", "original_bytes", "rows",
                         "same", "changed", "missing", "extra", "confidence", "frames_read", "gaps", "read_seconds",
                         "error"])
        for t in tests:
            o = t["original"]
            writer.writerow([t["video"], "original", "", "", "", "", o["size"], o["size"], o["rows"], o["rows"],
                             0, 0, 0, o["conf"], o["frames_read"], o["gaps"], o["seconds"], ""])
            for r in t["variants"]:
                v = r["variant"]
                if "error" in r:
                    writer.writerow([t["video"], v.name, v.codec, v.crf, v.fps, v.width] + [""] * 11 + [r["error"]])
                    continue
                writer.writerow([t["video"], v.name, v.codec, v.crf, v.fps, v.width, r["size"], o["size"], r["rows"],
                                 r["same"], r["changed"], r["missing"], r["extra"], r["conf"], r["frames_read"],
                                 r["gaps"], r["seconds"], ""])
            f_ = t["frames"]
            writer.writerow([t["video"], "frames only (PNG)", "", "", "", "", f_["size"], o["size"]] + [""] * 10)


def run(target, service, *, variants=None, keep=None, jobs=1, csv_path=None, fps=3.0, out=None):
    """The whole test. Returns the process exit code."""
    out = out or sys.stdout
    variants = variants or DEFAULT_VARIANTS
    available = available_encoders()
    usable = [v for v in variants if encoder_for(v, available)]
    for v in variants:
        if v not in usable:
            print(f"skipping {v.name}: no {v.codec} encoder in this ffmpeg", file=out)
    files = pipeline.videos(target)
    if not files:
        print(f"no videos in {target}", file=sys.stderr)
        return 1
    if jobs > 1:
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")  # one core per tesseract when several run at once
    workdir = Path(keep) if keep else Path(tempfile.mkdtemp(prefix="compress-test-"))
    workdir.mkdir(parents=True, exist_ok=True)
    log = lambda text: print(text, file=out, flush=True)
    try:
        tests = [test_video(path, service, usable, workdir=workdir, available=available, jobs=jobs, log=log,
                            fps=fps) for path in files]
    finally:
        if not keep:
            shutil.rmtree(workdir, ignore_errors=True)
    for line in report(tests, usable):
        print(line, file=out)
    if csv_path:
        write_csv(tests, csv_path)
        print(f"\nwrote {csv_path}", file=out)
    if keep:
        print(f"copies and frames kept in {workdir}", file=out)
    return 0

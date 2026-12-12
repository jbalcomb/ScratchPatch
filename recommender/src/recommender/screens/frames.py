"""Frames from a screen recording, as 8-bit grayscale, through ffmpeg.

ffmpeg writes raw gray pixels to a pipe; Python only slices rows (crop), inverts dark screens and skips
frames that barely changed since the last one kept, so a pause in the scroll costs one OCR run, not ten.
Nothing here needs a Python image library.
"""

import json
import subprocess
from dataclasses import dataclass


@dataclass
class Frame:
    index: int          # position among sampled frames
    time: float         # seconds into the video
    width: int
    height: int         # after cropping
    top: int            # first row of the crop, in the original frame
    pixels: bytes       # width * height gray bytes, dark text on a light background

    def pgm(self):
        """Binary PGM: tesseract (Leptonica) reads it directly."""
        return b"P5\n%d %d\n255\n" % (self.width, self.height) + self.pixels


class FrameError(RuntimeError):
    pass


def probe(video):
    """(width, height, duration seconds) of the first video stream, rotation applied."""
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height:stream_side_data=rotation:stream_tags=rotate:format=duration",
             "-of", "json", str(video)], capture_output=True, text=True, check=True).stdout
    except FileNotFoundError as error:
        raise FrameError("ffprobe not found: install ffmpeg") from error
    except subprocess.CalledProcessError as error:
        raise FrameError(f"ffprobe could not read {video}: {error.stderr.strip()}") from error
    info = json.loads(out)
    stream = (info.get("streams") or [{}])[0]
    width, height = stream.get("width"), stream.get("height")
    if not width or not height:
        raise FrameError(f"no video stream in {video}")
    rotation = 0
    for side in stream.get("side_data_list") or []:
        rotation = side.get("rotation", rotation)
    rotation = int((stream.get("tags") or {}).get("rotate", rotation) or 0)
    if abs(rotation) % 180 == 90:
        width, height = height, width
    return width, height, float((info.get("format") or {}).get("duration") or 0)


INVERT = bytes(255 - i for i in range(256))


def sample(video, *, fps=3.0, crop=(0.10, 0.84), width=1080, min_change=2.0):
    """Yield Frames `fps` times a second, cropped to the fraction of the height in `crop`.

    Dark screens (mean below middle grey) are inverted so the text is dark on light, which is what
    tesseract reads best. A frame whose mean absolute difference from the last frame yielded is under
    `min_change` (0-255 scale, on a coarse grid) is skipped. Frames are scaled to `width` first.
    """
    # Every recording is scaled to the same width (1080, a common phone width): tesseract reads small
    # text better scaled up, and the layout thresholds see similar sizes from every phone.
    source_width, source_height, _ = probe(video)
    height = round(source_height * width / source_width / 2) * 2  # even: ffmpeg's scale wants that
    top, bottom = int(height * crop[0]), int(height * crop[1])
    size = width * height
    command = ["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"fps={fps},scale={width}:{height}",
               "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError as error:
        raise FrameError("ffmpeg not found: install ffmpeg") from error
    last = None
    index = 0
    try:
        while True:
            raw = process.stdout.read(size)
            if len(raw) < size:
                break
            pixels = raw[top * width:bottom * width]
            grid = _grid(pixels, width, bottom - top)
            if last is None or _difference(grid, last) >= min_change:
                last = grid
                if sum(grid) / len(grid) < 128:
                    pixels = pixels.translate(INVERT)
                yield Frame(index, index / fps, width, bottom - top, top, pixels)
            index += 1
    finally:
        process.stdout.close()
        stderr = process.stderr.read().decode(errors="replace")
        process.stderr.close()
        code = process.wait()
    if code != 0 and index == 0:
        raise FrameError(f"ffmpeg could not read {video}: {stderr.strip()}")


def _grid(pixels, width, height, step=8):
    return [pixels[y * width + x] for y in range(0, height, step) for x in range(0, width, step)]


def _difference(a, b):
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)

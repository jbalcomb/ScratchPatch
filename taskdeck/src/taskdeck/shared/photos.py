"""Photos on the phone, for the photo picker: finding them newest first, and the small thumbnail a camera stores
inside each JPEG (EXIF), so a grid of hundreds of photos never reads whole photos. Standard library only."""

from __future__ import annotations

import hashlib
import os
import struct
import time
from dataclasses import dataclass
from pathlib import Path

IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".heic")
SKIP_FOLDERS = {"Android", ".thumbnails", ".trashed", "cache"}
MAX_DEPTH = 3       # DCIM/Camera/... is deep enough; the phone's root is not scanned to the bottom
MAX_PHOTOS = 5000   # stop scanning after this many (newest first is then among these)
HEAD_BYTES = 128 * 1024  # an EXIF block (with its thumbnail) is at most 64 KB, near the start of the file


@dataclass(frozen=True)
class Photo:
    path: Path
    modified: float

    @property
    def name(self) -> str:
        return self.path.name


def is_image(name: str) -> bool:
    return name.lower().endswith(IMAGE_EXTENSIONS)


def scan(folder: Path, max_depth: int = MAX_DEPTH, limit: int = MAX_PHOTOS) -> list[Photo]:
    """Images in ``folder`` and its subfolders (hidden ones and Android/ skipped), newest first.
    A folder that can't be read is skipped."""
    found: list[Photo] = []
    todo = [(folder, 0)]
    while todo and len(found) < limit:
        current, depth = todo.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.name.startswith(".") or entry.name in SKIP_FOLDERS:
                        continue
                    try:
                        if entry.is_dir():
                            if depth < max_depth:
                                todo.append((Path(entry.path), depth + 1))
                        elif is_image(entry.name):
                            found.append(Photo(Path(entry.path), entry.stat().st_mtime))
                    except OSError:
                        continue
        except OSError:
            continue
    found.sort(key=lambda p: -p.modified)
    return found


def subfolders(folder: Path) -> list[Path]:
    """Visible subfolders, A–Z (for the folder chips)."""
    try:
        with os.scandir(folder) as it:
            out = [Path(e.path) for e in it if not e.name.startswith(".") and e.name not in SKIP_FOLDERS and e.is_dir()]
    except OSError:
        return []
    return sorted(out, key=lambda p: p.name.lower())


def day_label(ts: float, now: float | None = None) -> str:
    """Google Photos style headings: Today, Yesterday, weekday this week, else "Nov 3" (", 2025" in another year)."""
    now = time.time() if now is None else now
    t, n = time.localtime(ts), time.localtime(now)
    days = (time.mktime(n[:3] + (0, 0, 0, 0, 0, -1)) - time.mktime(t[:3] + (0, 0, 0, 0, 0, -1))) / 86400
    if round(days) == 0:
        return "Today"
    if round(days) == 1:
        return "Yesterday"
    if 1 < days < 7:
        return time.strftime("%A", t)
    label = f"{time.strftime('%b', t)} {t.tm_mday}"
    return label if t.tm_year == n.tm_year else f"{label}, {t.tm_year}"


def exif_thumbnail(path: Path) -> tuple[bytes | None, int]:
    """(the JPEG thumbnail stored in the photo's EXIF, or None; the photo's EXIF orientation, 1 when unknown).
    Orientation 3, 6 and 8 mean the picture is shown turned 180°, 90° clockwise and 90° counter-clockwise."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(HEAD_BYTES)
    except OSError:
        return None, 1
    if head[:2] != b"\xff\xd8":
        return None, 1
    i = 2
    while i + 4 <= len(head) and head[i] == 0xFF:
        marker, size = head[i + 1], struct.unpack(">H", head[i + 2:i + 4])[0]
        if marker == 0xE1 and head[i + 4:i + 10] == b"Exif\x00\x00":
            return _from_tiff(head[i + 10:i + 2 + size])
        if marker in (0xDA, 0xD9):  # image data starts: no EXIF
            break
        i += 2 + size
    return None, 1


def _from_tiff(tiff: bytes) -> tuple[bytes | None, int]:
    try:
        endian = {b"II": "<", b"MM": ">"}[tiff[:2]]
        u16 = lambda off: struct.unpack(endian + "H", tiff[off:off + 2])[0]  # noqa: E731
        u32 = lambda off: struct.unpack(endian + "I", tiff[off:off + 4])[0]  # noqa: E731

        def tags(ifd: int) -> dict[int, int]:
            out = {}
            for n in range(u16(ifd)):
                entry = ifd + 2 + 12 * n
                tag, kind = u16(entry), u16(entry + 2)
                out[tag] = u16(entry + 8) if kind == 3 else u32(entry + 8)
            return out

        ifd0 = u32(4)
        orientation = tags(ifd0).get(0x0112, 1)
        next_ifd = u32(ifd0 + 2 + 12 * u16(ifd0))
        if not next_ifd:
            return None, orientation
        ifd1 = tags(next_ifd)
        start, length = ifd1.get(0x0201), ifd1.get(0x0202)
        if not start or not length or start + length > len(tiff):
            return None, orientation
        thumb = tiff[start:start + length]
        return (thumb if thumb[:2] == b"\xff\xd8" else None), orientation
    except (KeyError, struct.error, IndexError):
        return None, 1


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) from a JPEG's frame header, as stored (before any EXIF turn); None if not found."""
    if data[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 9 <= len(data) and data[i] == 0xFF:
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # no length
            i += 2
            continue
        size = struct.unpack(">H", data[i + 2:i + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # a start-of-frame
            height, width = struct.unpack(">HH", data[i + 5:i + 9])
            return width, height
        i += 2 + size
    return None


def shown_size(data: bytes) -> tuple[int, int] | None:
    """(width, height) as the photo is shown: a portrait photo stored sideways (EXIF orientation 5-8) swapped."""
    size = jpeg_size(data)
    if size is None:
        return None
    return (size[1], size[0]) if _orientation(data) in (5, 6, 7, 8) else size


def _orientation(data: bytes) -> int:
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker, size = data[i + 1], struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker == 0xE1 and data[i + 4:i + 10] == b"Exif\x00\x00":
            return _from_tiff(data[i + 10:i + 2 + size])[1]
        if marker in (0xDA, 0xD9):
            break
        i += 2 + size
    return 1


# ---- the photo's checksum, as the photo OCR service computes it ---------------------------------------------
# A copy of photo-ocr/photohash.py: the same picture gets the same checksum however it was re-tagged (orientation,
# date) or re-saved with data appended, so the phone can ask the service which photos it already has before
# uploading megabytes. Both projects' tests hash TEST_JPEG to TEST_JPEG_HASH, so the copies can't drift apart.

# A minimal JPEG-shaped byte string: start, an EXIF block, a quantization table, a scan (with a stuffed 0xFF00
# and a restart marker), the end, and trailing data. Both projects' tests hash it to TEST_JPEG_HASH.
TEST_JPEG = (b"\xff\xd8" + b"\xff\xe1\x00\x08Exif\x00\x00" + b"\xff\xdb\x00\x04\x01\x02"
             + b"\xff\xda\x00\x03\x01" + b"\x10\xff\x00\x20\xff\xd0\x30" + b"\xff\xd9" + b"MOTION-VIDEO")
TEST_JPEG_HASH = "jpeg:f77063059e61274863b1f2d6d3cb2a43d4160d8bcf9cc3230d0e16d18a6ca5d0"


def _is_metadata(marker: int) -> bool:
    return 0xE0 <= marker <= 0xEF or marker == 0xFE  # APPn (EXIF, XMP, ICC, JFIF...) and COM


def content_hash(data: bytes) -> str:
    """'jpeg:<sha256 of the image data>' for a JPEG, 'file:<sha256 of every byte>' for anything else (or a JPEG
    that doesn't parse)."""
    if data[:2] != b"\xff\xd8":
        return "file:" + hashlib.sha256(data).hexdigest()
    h = hashlib.sha256(b"\xff\xd8")
    i, n = 2, len(data)
    while i + 1 < n:
        if data[i] != 0xFF:
            break  # not where a marker should be: not a JPEG we understand
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte before a marker
            i += 1
            continue
        if marker == 0xD9:  # end of image: anything after it is not the picture
            h.update(b"\xff\xd9")
            return "jpeg:" + h.hexdigest()
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:  # markers without a length
            h.update(data[i:i + 2])
            i += 2
            continue
        if i + 4 > n:
            break
        length = int.from_bytes(data[i + 2:i + 4], "big")
        end = i + 2 + length
        if length < 2 or end > n:
            break
        if not _is_metadata(marker):
            h.update(data[i:end])
        i = end
        if marker == 0xDA:  # start of scan: the compressed picture runs to the next real marker
            j = i
            while True:
                j = data.find(b"\xff", j)
                if j < 0 or j + 1 >= n:
                    h.update(data[i:])
                    return "jpeg:" + h.hexdigest()
                nxt = data[j + 1]
                if nxt == 0x00 or 0xD0 <= nxt <= 0xD7 or nxt == 0xFF:  # stuffed byte, restart marker, fill
                    j += 1 if nxt == 0xFF else 2
                    continue
                h.update(data[i:j])
                i = j
                break
    return "file:" + hashlib.sha256(data).hexdigest()

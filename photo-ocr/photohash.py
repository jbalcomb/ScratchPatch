"""One checksum per photo that ignores its metadata, so the same picture is caught however it was re-tagged.

A gallery "rotate" on a JPEG usually changes only the orientation tag, and fixing a photo's date only the date:
the picture itself is unchanged. ``content_hash`` hashes a JPEG's image data alone, leaving out its metadata
blocks (APP0-APP15: EXIF with the orientation tag and dates, XMP, ICC; and comments), and stops at the end of
the image, so data appended after it (a Pixel motion photo's video) doesn't count either. Other files are
hashed whole.

TaskDeck has the same function (taskdeck/src/taskdeck/shared/photos.py, ``content_hash``), so the phone can ask
which photos the service already has before uploading them. Both sides test it against the same bytes
(tests: TEST_JPEG), so they can't drift apart.
"""
from __future__ import annotations

import hashlib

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

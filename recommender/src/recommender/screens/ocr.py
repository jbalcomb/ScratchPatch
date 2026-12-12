"""Text lines from a frame, through the tesseract command line (TSV output)."""

import os
import subprocess
from dataclasses import dataclass, field


@dataclass
class Line:
    text: str
    left: int
    top: int
    right: int
    bottom: int
    conf: float                     # mean word confidence, 0-100
    words: list = field(default_factory=list)

    @property
    def height(self):
        return self.bottom - self.top


# Tesseract's OpenMP threads spin against each other when more than one tesseract runs (two imports,
# or an import beside the tests): a frame that takes half a second alone took minutes. One thread
# each is about as fast for these small frames.
_ENV = {**os.environ, "OMP_THREAD_LIMIT": "1"}


class OcrError(RuntimeError):
    pass


def read_lines(frame, *, lang="eng", psm=11, tesseract="tesseract"):
    """OCR a frames.Frame (or anything with .pgm()) into Lines, top to bottom.

    psm 11 (sparse text) keeps a short title apart from the album art beside it; the default page
    modes sometimes read the two as one garbled line.
    """
    try:
        result = subprocess.run([tesseract, "stdin", "stdout", "-l", lang, "--psm", str(psm), "tsv"],
                                input=frame.pgm(), capture_output=True, check=True, env=_ENV)
    except FileNotFoundError as error:
        raise OcrError("tesseract not found: install tesseract-ocr") from error
    except subprocess.CalledProcessError as error:
        raise OcrError(f"tesseract failed: {error.stderr.decode(errors='replace').strip()}") from error
    return parse_tsv(result.stdout.decode("utf-8", errors="replace"))


def parse_tsv(tsv):
    """Group tesseract's word rows into lines. Exposed for tests."""
    lines = {}
    rows = tsv.splitlines()
    for row in rows[1:]:
        parts = row.split("\t")
        if len(parts) < 12 or parts[0] != "5":
            continue
        text = parts[11].strip()
        conf = float(parts[10])
        if not text or conf < 0:
            continue
        key = (int(parts[2]), int(parts[3]), int(parts[4]))  # block, paragraph, line
        left, top, width, height = (int(v) for v in parts[6:10])
        lines.setdefault(key, []).append((left, top, left + width, top + height, conf, text))
    out = []
    for words in lines.values():
        words.sort()
        out.append(Line(text=" ".join(w[5] for w in words),
                        left=min(w[0] for w in words), top=min(w[1] for w in words),
                        right=max(w[2] for w in words), bottom=max(w[3] for w in words),
                        conf=sum(w[4] for w in words) / len(words), words=words))
    out.sort(key=lambda line: (line.top, line.left))
    return out

"""Join the items of overlapping frames into one list.

Scrolling slowly, each frame shares rows with the one before. Find where the new frame's rows line up with
the end of the list so far, add what's new, and keep every reading of a row: the final text is the reading
with the most confidence behind it, so one blurry frame doesn't decide a title.
"""

import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher

SAME = 0.8      # similarity for "this is the same row"
VARIANT = 0.55  # similar enough to be a bad reading of the row expected at this position


def normal(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


DIGITS = re.compile(r"\d+")


def similarity(a, b):
    """0..1 between two rows' keys. Rows that differ only in a number ("Part 1", "Part 2") are
    different rows, however close the rest is."""
    ratio = SequenceMatcher(None, a.key, b.key, autojunk=False).ratio()
    da, db = DIGITS.findall(a.key), DIGITS.findall(b.key)
    if da and db and da != db:  # one side only: more likely an OCR slip (l -> 1)
        ratio = min(ratio, VARIANT - 0.01)
    return ratio


class Row:
    """One list row and every reading of it."""

    def __init__(self, item, frame):
        self.readings = [(item, frame)]
        self.key = _key(item)

    def add(self, item, frame):
        self.readings.append((item, frame))
        self.key = _key(self.best())

    def best(self):
        votes = defaultdict(float)
        first = {}
        for item, _ in self.readings:
            key = _key(item)
            votes[key] += max(item.conf, 1.0)
            if key not in first or item.conf > first[key].conf:
                first[key] = item
        return first[max(votes, key=votes.get)]

    @property
    def frames(self):
        return sorted({frame for _, frame in self.readings})


class _Probe:
    def __init__(self, item):
        self.key = _key(item)


def _key(item):
    return normal(item.title) + " | " + normal(item.subtitle)


class Stitcher:
    def __init__(self):
        self.rows = []
        self.gaps = []      # frame indexes where no overlap was found: rows may be missing there

    def add_frame(self, items, frame):
        if not items:
            return
        rows = self.rows
        if not rows:
            rows.extend(Row(item, frame) for item in items)
            return
        probes = [_Probe(item) for item in items]
        window = max(0, len(rows) - 3 * len(items) - 5)
        best = None  # (run length, i, j)
        for j, probe in enumerate(probes):
            for i in range(window, len(rows)):
                if similarity(probe, rows[i]) < SAME:
                    continue
                run = 1
                while (j + run < len(probes) and i + run < len(rows)
                       and similarity(probes[j + run], rows[i + run]) >= SAME):
                    run += 1
                if best is None or (run, i) > (best[0], best[1]):
                    best = (run, i, j)
        if best is None:
            self.gaps.append(frame)
            rows.extend(Row(item, frame) for item in items)
            return
        _, i, j = best
        # Rows above the anchor: already in the list; add them as readings where they line up.
        # (Look a couple of rows further up too, in case this frame missed one.)
        for t in range(j):
            p = i - (j - t)
            near = [(similarity(probes[t], rows[q]), q) for q in range(max(0, p - 2), p + 1) if q >= 0]
            if near and max(near)[0] >= VARIANT:
                rows[max(near)[1]].add(items[t], frame)
        rows[i].add(items[j], frame)
        p = i
        for t in range(j + 1, len(items)):
            nxt = p + 1
            if nxt >= len(rows):
                rows.append(Row(items[t], frame))
                p = nxt
            elif similarity(probes[t], rows[nxt]) >= SAME:
                rows[nxt].add(items[t], frame)
                p = nxt
            elif nxt + 1 < len(rows) and similarity(probes[t], rows[nxt + 1]) >= SAME:
                rows[nxt + 1].add(items[t], frame)  # this frame missed a row
                p = nxt + 1
            elif similarity(probes[t], rows[nxt]) >= VARIANT:
                rows[nxt].add(items[t], frame)      # a poor reading of the expected row
                p = nxt
            else:
                rows.insert(nxt, Row(items[t], frame))  # earlier frames missed this one
                p = nxt

    def result(self):
        return [(row.best(), row) for row in self.rows]

"""Join the items of overlapping frames into one list.

Scrolling slowly, each frame shares rows with the one before. Find where the new frame's rows line up with
the end of the list so far, add what's new, and keep every reading of a row: the final text is the reading
with the most confidence behind it, so one blurry frame doesn't decide a title.
"""

import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher

SAME = 0.8      # similarity for "this is the same row" (same artist: titles about 75% alike)
VARIANT = 0.7   # similar enough to be a bad reading of the row expected at this position (titles ~60%)


def normal(text):
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


DIGITS = re.compile(r"\d+")


def similarity(a, b):
    """0..1 between two rows, mostly on the title: rows of one album share the artist, and that
    shouldn't make two different songs look alike. Titles that differ only in a number ("Part 1",
    "Part 2") are different rows, however close the rest is."""
    title = SequenceMatcher(None, a.title, b.title, autojunk=False).ratio()
    sub = SequenceMatcher(None, a.sub, b.sub, autojunk=False).ratio() if (a.sub or b.sub) else 1.0
    ratio = 0.75 * title + 0.25 * sub
    da, db = DIGITS.findall(a.title), DIGITS.findall(b.title)
    if da and db and da != db:  # one side only: more likely an OCR slip (l -> 1)
        ratio = min(ratio, VARIANT - 0.01)
    return ratio


class Row:
    """One list row and every reading of it."""

    def __init__(self, item, frame):
        self.readings = [(item, frame)]
        self.title, self.sub = normal(item.title), normal(item.subtitle)

    def add(self, item, frame):
        self.readings.append((item, frame))
        best = self.best()
        self.title, self.sub = normal(best.title), normal(best.subtitle)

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
        self.title, self.sub = normal(item.title), normal(item.subtitle)


def _key(item):
    return normal(item.title) + " | " + normal(item.subtitle)


class Stitcher:
    def __init__(self):
        self.rows = []
        self.gaps = []      # frame indexes where no overlap was found: rows may be missing there

    def overlaps(self, items):
        """Whether these items line up with the list so far (always True for the first frame)."""
        return not self.rows or self._anchor([_Probe(item) for item in items]) is not None

    def _anchor(self, probes):
        rows = self.rows
        window = max(0, len(rows) - 3 * len(probes) - 5)
        best = None  # (run length, i, j)
        for j, probe in enumerate(probes):
            for i in range(window, len(rows)):
                if similarity(probe, rows[i]) < SAME:
                    continue
                run = 1
                while (j + run < len(probes) and i + run < len(rows)
                       and similarity(probes[j + run], rows[i + run]) >= SAME):
                    run += 1
                # Prefer a run that reaches the end of the list: scrolling down, a frame continues
                # the list. Playlists repeat songs (an album, then a compilation with the same
                # tracks), and the longest run can be an earlier copy.
                score = (i + run == len(rows), run, i)
                if best is None or score > best[0]:
                    best = (score, i, j)
        return best and (best[0][1], best[1], best[2])

    def add_frame(self, items, frame):
        if not items:
            return
        rows = self.rows
        if not rows:
            rows.extend(Row(item, frame) for item in items)
            return
        probes = [_Probe(item) for item in items]
        best = self._anchor(probes)
        if best is None:
            self.gaps.append(frame)
            rows.extend(Row(item, frame) for item in items)
            return
        _, i, j = best
        # Rows above the anchor: walk back up the list, matching as below; a row the list doesn't
        # have yet (earlier frames missed it) goes in where it belongs, the very top included.
        p = i
        for t in range(j - 1, -1, -1):
            prv = p - 1
            if prv >= 0 and similarity(probes[t], rows[prv]) >= SAME:
                rows[prv].add(items[t], frame)
                p = prv
            elif prv >= 1 and similarity(probes[t], rows[prv - 1]) >= SAME:
                rows[prv - 1].add(items[t], frame)
                p = prv - 1
            elif prv >= 0 and similarity(probes[t], rows[prv]) >= VARIANT:
                rows[prv].add(items[t], frame)
                p = prv
            else:
                rows.insert(p, Row(items[t], frame))
                i += 1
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

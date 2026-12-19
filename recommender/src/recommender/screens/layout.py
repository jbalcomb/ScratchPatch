"""Text lines -> blocks, one block per list row on screen.

A list row in these apps is a thumbnail on the left and two or three lines of text in a column beside it.
So: find the text column (the most common left edge), keep the lines that start there, and split them
where the vertical gap is bigger than the gap inside a row. Rows cut by the top or bottom of the frame are
dropped; the next or previous frame has them whole.
"""

from collections import Counter
from statistics import median


def blocks(lines, frame_width, frame_height, *, column_tolerance=(0.03, 0.07), min_conf=30):
    lines = [line for line in lines if line.conf >= min_conf and _has_letters(line.text)]
    if not lines:
        return []
    column = text_column(lines, frame_width)
    # Lines may start a little right of the column (Spotify's explicit "E" badge, a download arrow)
    # but not left of it, where the thumbnails are.
    lo, hi = column - column_tolerance[0] * frame_width, column + column_tolerance[1] * frame_width
    lines = [line for line in lines if lo <= line.left <= hi]
    if not lines:
        return []
    height = median(line.height for line in lines)
    split = row_gap(lines, height)
    groups = [[lines[0]]]
    for line in lines[1:]:
        if line.top - groups[-1][-1].bottom > split:
            groups.append([line])
        else:
            groups[-1].append(line)
    # A row near the top or bottom of the crop may have lost lines past the edge. Drop it if it's
    # close to the edge and shorter than a typical row, or touching the edge; a neighbouring frame has it whole.
    span = median(g[-1].bottom - g[0].top for g in groups)
    pitch = median(b[0].top - a[0].top for a, b in zip(groups, groups[1:])) if len(groups) > 1 else 3 * height
    def cut(group, distance):
        return distance < 0.5 * height or (distance < pitch and group[-1].bottom - group[0].top < 0.8 * span)
    if groups and cut(groups[0], groups[0][0].top):
        groups = groups[1:]
    if groups and cut(groups[-1], frame_height - groups[-1][-1].bottom):
        groups = groups[:-1]
    return groups


def row_gap(lines, height):
    """The gap above which a line starts a new row.

    Gaps come in two sizes: between lines of one row and between rows. Split the sorted gaps into the
    two groups that are tightest around their own means (1-D two-means), and cut halfway between the
    means if they're clearly apart. Otherwise (one row on screen, say) every gap over 1.2 line heights
    splits.
    """
    gaps = sorted(b.top - a.bottom for a, b in zip(lines, lines[1:]))
    fallback = 1.2 * height
    if len(gaps) < 2:
        return fallback
    best = None
    for k in range(1, len(gaps)):
        small, big = gaps[:k], gaps[k:]
        ms, mb = sum(small) / len(small), sum(big) / len(big)
        cost = sum((g - ms) ** 2 for g in small) + sum((g - mb) ** 2 for g in big)
        if best is None or cost < best[0]:
            best = (cost, ms, mb)
    _, ms, mb = best
    if mb - ms < 0.5 * height or mb < 1.5 * max(ms, 0.1 * height):
        return fallback
    return (ms + mb) / 2


def text_column(lines, frame_width):
    """The left edge most lines share (bucketed to 1% of the width), weighted by text length."""
    bucket = max(1, frame_width // 100)
    votes = Counter()
    for line in lines:
        votes[line.left // bucket] += len(line.text)
    best = votes.most_common(1)[0][0]
    near = [line.left for line in lines if abs(line.left // bucket - best) <= 1]
    return median(near)


def _has_letters(text):
    return sum(ch.isalnum() for ch in text) >= 2

"""Blocks of text lines -> list items, one parser per app screen.

A parser gets the blocks of one frame, top to bottom, and returns its items. STOPS has, per app, the
text that marks the end of the list (Spotify's "Recommended" songs under a playlist): the pipeline looks
for it in every line of a frame, cuts the frame there and reads no later frames.

To add an app: write a function with the same shape and add it to PARSERS (and STOPS if it has one). Item.title and
Item.subtitle are what stitching compares, so put the stable text there.
"""

import re
from dataclasses import dataclass, field


@dataclass
class Item:
    title: str
    subtitle: str = ""
    fields: dict = field(default_factory=dict)
    conf: float = 0.0


def _conf(lines):
    return sum(line.conf for line in lines) / len(lines)


def _clean(text):
    # Sans-serif capital I reads as lowercase l: "lvory". No English word starts with l + consonant
    # (other than "ll"/"ly"), so those get their I back.
    text = re.sub(r"\bl(?=[bcdfghjkmnpqrstvwxz])", "I", text)
    text = text.replace("|", "I").replace("—", "-").replace("’", "'")
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip(" .:;,_-~*»«>•·").rstrip(" :")


# --- Spotify: playlist, Liked Songs, album ---------------------------------------------------------------

SPOTIFY_STOP = re.compile(r"^(recommended( songs)?|based on (what'?s|the songs) in this playlist|you might also like)\b",
                          re.IGNORECASE)
# The explicit badge reads as "E", "[E]", "(E)", "©" or "@" before the artist; the downloaded arrow as
# assorted punctuation. Both come before the artist name.
SPOTIFY_BADGES = re.compile(r"^(?:(?:\[?E\]?|\(E\)|[©@®¢€£©¥]|[^\w\s\"'(]{1,2})\s+)+")
# Rows with a music video say "▶ Video • Artist"; the play icon reads as anything.
SPOTIFY_VIDEO = re.compile(r"^.{0,6}?\bVideo\s*[«»•·.,:;*-]?\s+")
SPOTIFY_UI = re.compile(r"^(shuffle|play|add|sort|search|edit|liked songs|your library|home|premium|"
                        r"add to (this )?playlist|\d+ songs?.*|\d+ (hr|min).*)$", re.IGNORECASE)


def spotify(blocks):
    """Rows are a title line and an artist line (album and Liked Songs too).

    Album isn't on these screens; `resolve` looks the track up and fills it in.
    """
    items = []
    for block in blocks:
        texts = [_clean(line.text) for line in block]
        if len(block) < 2:
            continue
        subtitle = SPOTIFY_VIDEO.sub("", texts[1])
        video = subtitle != texts[1]
        title, subtitle = texts[0], SPOTIFY_BADGES.sub("", subtitle).strip()
        explicit = SPOTIFY_BADGES.match(texts[1]) is not None and not video
        if not title or not subtitle or SPOTIFY_UI.match(title):
            continue
        artists = [a.strip() for a in subtitle.split(",") if a.strip()]
        items.append(Item(title, subtitle, {"artists": artists, "explicit_badge": explicit, "video": video}, _conf(block[:2])))
    return items


# --- YouTube: Watch later, playlists, history (phone app) --------------------------------------------------

YOUTUBE_META = re.compile(r"(views?|watched|ago|\s[•·]\s)", re.IGNORECASE)


def youtube(blocks):
    """Rows are a title (one or two lines) and "Channel · 1.2M views · 3 years ago"."""
    items = []
    for block in blocks:
        texts = [_clean(line.text) for line in block]
        meta_at = next((i for i in range(len(texts) - 1, 0, -1) if YOUTUBE_META.search(block[i].text)), None)
        if meta_at is None:
            if len(texts) < 2:
                continue
            meta_at = len(texts) - 1
        title = " ".join(texts[:meta_at])
        meta = block[meta_at].text
        channel = _clean(re.split(r"\s[•·]\s|\s\W\s", meta)[0])
        if not title:
            continue
        items.append(Item(title, channel, {"channel": channel, "meta": _clean(meta)}, _conf(block)))
    return items


# --- Anything else: first line is the title, the rest the subtitle ------------------------------------------

def generic(blocks):
    items = []
    for block in blocks:
        texts = [_clean(line.text) for line in block]
        if texts[0]:
            items.append(Item(texts[0], " / ".join(t for t in texts[1:] if t), {}, _conf(block)))
    return items


PARSERS = {"spotify": spotify, "youtube": youtube, "generic": generic}
STOPS = {"spotify": SPOTIFY_STOP}

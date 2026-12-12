"""Spotify rows read off the screen -> track URIs, through search.

The screen gives title and artist, sometimes cut short with "…". Search for them, score each result by
how well title and artist match, and keep the best if it's good enough. Matched tracks go into `tracks`
like any other the capture has seen, so the album and duration come with them.

Search returns at most 10 results per call since February 2026; we ask for 5.
"""

import json
import re
from difflib import SequenceMatcher

from .stitch import normal

ACCEPT = 0.72


def score(title, artists, track):
    """0..1: title similarity (prefix match for titles cut short) weighted 0.6, artist 0.4."""
    want_title = normal(re.sub(r"(\.\.\.|…)$", "", title))
    got_title = normal(track.get("name", ""))
    # Spotify cuts long titles to the screen width, with or without a visible "…".
    if len(want_title) >= 8 and got_title.startswith(want_title):
        title_score = 1.0
    else:
        title_score = max(SequenceMatcher(None, want_title, got_title).ratio(),
                          SequenceMatcher(None, want_title, normal(re.sub(r"\s*[(\[-].*$", "",
                                                                          track.get("name", "")))).ratio())
    names = [normal(a.get("name", "")) for a in track.get("artists", [])]
    wanted = [normal(a) for a in artists] or [""]
    artist_score = max((SequenceMatcher(None, w, n).ratio() for w in wanted for n in names), default=0.0)
    return 0.6 * title_score + 0.4 * artist_score


def query(title, artists):
    title = re.sub(r"(\.\.\.|…)$", "", title).strip()
    artist = artists[0] if artists else ""
    q = f'track:"{title}"'
    return q + (f' artist:"{artist}"' if artist else "")


def resolve_capture(client, spotify_store, capture_id, *, again=False):
    """Fill track_uri for the Spotify rows of a capture. Returns (matched, unmatched)."""
    db = spotify_store.db
    rows = db.execute("SELECT position, title, subtitle, fields, track_uri FROM screen_items "
                      "WHERE capture_id = ? ORDER BY position", (capture_id,)).fetchall()
    matched = unmatched = 0
    for row in rows:
        if row["track_uri"] and not again:
            matched += 1
            continue
        artists = (json.loads(row["fields"] or "{}").get("artists")) or [row["subtitle"]]
        best, best_score = None, 0.0
        for q in (query(row["title"], artists), f"{row['title']} {artists[0]}"):
            found = (client.get("/search", q=q, type="track", limit=5) or {}).get("tracks", {}).get("items", [])
            for track in found:
                s = score(row["title"], artists, track)
                if s > best_score:
                    best, best_score = track, s
            if best_score >= 0.9:
                break
        if best and best_score >= ACCEPT:
            spotify_store.upsert_track(best)
            db.execute("UPDATE screen_items SET track_uri = ?, resolve_score = ? WHERE capture_id = ? AND position = ?",
                       (best["uri"], round(best_score, 3), capture_id, row["position"]))
            matched += 1
        else:
            db.execute("UPDATE screen_items SET resolve_score = ? WHERE capture_id = ? AND position = ?",
                       (round(best_score, 3), capture_id, row["position"]))
            unmatched += 1
    spotify_store.commit()
    return matched, unmatched

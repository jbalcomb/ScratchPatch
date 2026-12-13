"""The background pool: songs James hasn't put in a list, near the music he has.

The taste model needs contrast. Songs in his lists say "chosen"; to learn *which* characteristics made them
chosen, it compares them with songs from the same neighbourhood that weren't. The same pool is where the first
recommendations come from.

From Deezer (no sign-in):
  * for each artist in the lists: their top tracks (songs he hasn't saved by artists he likes), and
  * their related artists' top tracks (one step out: the discovery side).
Songs already in a list are left out (by Deezer id, and by title and artist). Pool songs are `songs` rows with
origin 'pool' and their artist's Deezer id; `taste features` then analyses them like the rest. They skip
MusicBrainz and Spotify (too slow for thousands, and not needed to score them).

`song_pool` records how each one was found: 'artist' (a listed artist's track) or 'related' (one step out),
and from which listed artist.
"""

import json
import logging
import random

from ..screens.stitch import normal
from ..spotify.store import utc
from .catalog import ensure as ensure_catalog
from .web import WebError

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS song_pool (
    song_id INTEGER PRIMARY KEY REFERENCES songs (id),
    found_by TEXT,
    seed_artist INTEGER,
    added_at TEXT
);
"""


def ensure(db):
    from .audio import ensure as ensure_audio  # song_audio is part of the duplicate check below
    ensure_catalog(db)
    ensure_audio(db)
    db.executescript(SCHEMA)
    # Two pool runs at once must not add a track twice. Older databases: drop duplicates first (keeping the copy
    # that has audio features), all under the write lock so no run adds one in between.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'songs_pool_deezer'").fetchone():
        db.commit()
        db.execute("BEGIN IMMEDIATE")
        try:
            keep = {r[0] for r in db.execute("""
                SELECT (SELECT s2.id FROM songs s2 LEFT JOIN song_audio a ON a.song_id = s2.id AND a.error IS NULL
                        WHERE s2.origin = 'pool' AND s2.deezer_id = s.deezer_id
                        ORDER BY a.song_id IS NULL, s2.id LIMIT 1)
                FROM songs s WHERE s.origin = 'pool' GROUP BY s.deezer_id""")}
            dupes = [r[0] for r in db.execute("SELECT id FROM songs WHERE origin = 'pool'") if r[0] not in keep]
            for song_id in dupes:
                for table in ("song_pool", "song_audio", "song_lists", "song_links"):
                    db.execute(f"DELETE FROM {table} WHERE song_id = ?", (song_id,))
                db.execute("DELETE FROM songs WHERE id = ?", (song_id,))
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS songs_pool_deezer ON songs (deezer_id) WHERE origin = 'pool'")
            db.commit()
        except BaseException:
            db.rollback()
            raise


def backfill_artists(db):
    """Songs linked before deezer_artist existed: read it from the stored Deezer answer."""
    for r in db.execute("""SELECT s.id, l.raw FROM songs s JOIN song_links l ON l.song_id = s.id AND l.source = 'deezer'
                           WHERE s.deezer_artist IS NULL""").fetchall():
        artist = (json.loads(r["raw"]).get("artist") or {}).get("id")
        if artist:
            db.execute("UPDATE songs SET deezer_artist = ? WHERE id = ?", (artist, r["id"]))


def _key(title, artist):
    return normal(title or "")[:40], normal((artist or "").split(",")[0])


def build(db, deezer, *, own=5, related=6, per_related=3, limit=4000, seed=1, say=print):
    """Add pool songs. -> (added, already there). Re-running adds what's new and keeps the rest."""
    ensure(db)
    backfill_artists(db)
    db.commit()
    listed_ids = {r[0] for r in db.execute("SELECT deezer_id FROM songs WHERE deezer_id IS NOT NULL")}
    listed_keys = {_key(r["title"], r["artist"]) for r in db.execute("SELECT title, artist FROM songs")}
    seeds = [r[0] for r in db.execute("""SELECT deezer_artist, COUNT(*) n FROM songs
                                         WHERE origin = 'list' AND deezer_artist IS NOT NULL
                                         GROUP BY deezer_artist ORDER BY n DESC""")]
    seed_set = set(seeds)
    found = {}  # deezer track id -> (track, found_by, seed)

    def take(tracks, found_by, seed_artist):
        for t in tracks:
            tid = t.get("id")
            if not tid or not t.get("title") or tid in listed_ids or tid in found or not t.get("readable", True):
                continue
            if _key(t.get("title"), (t.get("artist") or {}).get("name")) in listed_keys:
                continue
            found[tid] = (t, found_by, seed_artist)

    related_seen = set()
    for n, artist in enumerate(seeds, 1):
        try:
            take(_data(deezer.get(f"/artist/{artist}/top", limit=own + 5))[:own + 5], "artist", artist)
            used = 0
            for rel in _data(deezer.get(f"/artist/{artist}/related", limit=related * 2)):
                rid = rel.get("id")
                if used >= related:
                    break
                if not rid or rid in seed_set or rid in related_seen:  # each related artist asked once
                    continue
                related_seen.add(rid)
                used += 1
                take(_data(deezer.get(f"/artist/{rid}/top", limit=per_related)), "related", artist)
        except WebError as error:
            log.warning("artist %s: %s", artist, error)
        if n % 25 == 0:
            say(f"  {n}/{len(seeds)} artists, {len(found)} songs found")

    # Keep at most `own` per listed artist (the API's limit is loose) and `limit` in all, spread over artists.
    per_seed = {}
    picked = []
    for tid, (t, how, s) in found.items():
        if how == "artist":
            per_seed[s] = per_seed.get(s, 0) + 1
            if per_seed[s] > own:
                continue
        picked.append((tid, t, how, s))
    random.Random(seed).shuffle(picked)
    db.commit()
    db.execute("BEGIN IMMEDIATE")  # count and add under one lock, so two runs can't both fill the same room
    existing = db.execute("SELECT COUNT(*) FROM songs WHERE origin = 'pool'").fetchone()[0]
    room = max(0, limit - existing)
    added = 0
    for tid, t, how, s in picked:
        if added >= room:
            break
        cur = db.execute("""INSERT INTO songs (title, artist, deezer_id, deezer_artist, deezer_rank, origin, linked_at,
                                               resolved_at)
                            VALUES (?, ?, ?, ?, ?, 'pool', ?, ?)
                            ON CONFLICT (deezer_id) WHERE origin = 'pool' DO NOTHING""",
                         (t.get("title"), (t.get("artist") or {}).get("name"), tid, (t.get("artist") or {}).get("id"),
                          t.get("rank"), utc(), utc()))
        if not cur.rowcount:  # already in the pool
            continue
        db.execute("INSERT INTO song_pool (song_id, found_by, seed_artist, added_at) VALUES (?, ?, ?, ?)",
                   (cur.lastrowid, how, s, utc()))
        added += 1
    db.commit()
    return added, existing


def _data(answer):
    return [] if not answer or answer.get("error") else (answer.get("data") or [])

"""Link each catalog song to the open music databases, which hold its characteristics.

  Deezer       by ISRC (/track/isrc:...), else by title and artist search. Gives the Deezer id (for the
               30-second preview the audio analysis uses), BPM (0 = unknown), gain (loudness, dB) and rank
               (popularity).
  MusicBrainz  by ISRC: the recording, its artist, and their tags and genres (community-made, often sparse
               for a single recording, so the artist's are added).

Raw answers go to `song_links`, so new fields can be read later without asking again. MusicBrainz allows one
request a second, so about 700 songs take 30-40 minutes; Deezer is quicker. A song is linked once
(`--again` to redo).
"""

import json
import logging

from ..screens import resolve as screen_resolve
from ..spotify.store import utc
from .catalog import artists_of, ensure
from .web import WebError

log = logging.getLogger(__name__)


def link(db, deezer, musicbrainz, *, again=False, say=print):
    """-> (on Deezer, on MusicBrainz, looked at, failed). A song whose lookup failed (a site down or
    refusing) stays unlinked, so the next run tries it again."""
    ensure(db)
    where = "1" if again else "linked_at IS NULL"
    songs = db.execute(f"SELECT * FROM songs WHERE origin = 'list' AND {where} ORDER BY id").fetchall()
    on_deezer = on_mb = failed = 0
    artists = {}  # MusicBrainz artist id -> answer, asked once per run
    for n, song in enumerate(songs, 1):
        try:
            dz = _deezer(deezer, song)
            isrc = song["isrc"] or (dz or {}).get("isrc")
            mb = _musicbrainz(musicbrainz, isrc, artists) if isrc else None
        except WebError as error:
            log.warning("%s - %s: %s (left for the next run)", song["title"], song["artist"], error)
            failed += 1
            continue
        if dz:
            on_deezer += 1
            _keep(db, song["id"], "deezer", dz)
            db.execute("UPDATE songs SET deezer_id = ?, deezer_artist = ?, bpm = ?, gain = ?, deezer_rank = ?, "
                       "isrc = COALESCE(isrc, ?), release_date = COALESCE(release_date, ?) WHERE id = ?",
                       (dz.get("id"), (dz.get("artist") or {}).get("id"), dz.get("bpm") or None, dz.get("gain"),
                        dz.get("rank"), dz.get("isrc"), dz.get("release_date"), song["id"]))
        if mb:
            on_mb += 1
            _keep(db, song["id"], "musicbrainz", mb)
            db.execute("UPDATE songs SET mb_recording = ?, mb_artist = ?, tags = ? WHERE id = ?",
                       (mb["recording"]["id"], mb["artist_id"], json.dumps(mb["tags"]), song["id"]))
        db.execute("UPDATE songs SET linked_at = ? WHERE id = ?", (utc(), song["id"]))
        db.commit()  # each song on its own: the lookups are slow, and other containers share this database
        if n % 25 == 0:
            say(f"  {n}/{len(songs)} linked")
    db.commit()
    return on_deezer, on_mb, len(songs), failed


def _keep(db, song_id, source, raw):
    db.execute("INSERT INTO song_links (song_id, source, fetched_at, raw) VALUES (?, ?, ?, ?) "
               "ON CONFLICT (song_id, source) DO UPDATE SET fetched_at = excluded.fetched_at, raw = excluded.raw",
               (song_id, source, utc(), json.dumps(raw)))


def _ok(answer):
    """Deezer says 'not found' with 200 and an `error` object."""
    return answer if answer and not answer.get("error") else None


def _deezer(web, song):
    if song["isrc"]:
        found = _ok(web.get(f"/track/isrc:{song['isrc']}"))
        if found:
            return found
    artists = artists_of(song["artist"])
    title = song["title"]
    best, best_score = None, 0.0
    for q in (f'artist:"{artists[0]}" track:"{title}"' if artists else f'track:"{title}"', f"{title} {' '.join(artists[:1])}"):
        hits = (_ok(web.get("/search/track", q=q, limit=5)) or {}).get("data", [])
        for hit in hits:
            shaped = {"name": hit.get("title", ""), "artists": [{"name": (hit.get("artist") or {}).get("name", "")}]}
            s = screen_resolve.score(title, artists, shaped)
            if s > best_score:
                best, best_score = hit, s
        if best_score >= 0.9:
            break
    if best is None or best_score < screen_resolve.ACCEPT:
        return None
    return _ok(web.get(f"/track/{best['id']}")) or best  # the full track has bpm and gain


def _tags(entity):
    """Genres first (MusicBrainz's curated list), then other tags, each by vote count."""
    genres = sorted(entity.get("genres") or [], key=lambda t: -t.get("count", 0))
    tags = sorted(entity.get("tags") or [], key=lambda t: -t.get("count", 0))
    seen, out = set(), []
    for t in genres + tags:
        name = t.get("name")
        if name and name not in seen and t.get("count", 0) > 0:
            seen.add(name)
            out.append(name)
    return out


def _musicbrainz(web, isrc, artists):
    found = web.get(f"/isrc/{isrc}", fmt="json") or {}
    recordings = found.get("recordings") or []
    if not recordings:
        return None
    recording = web.get(f"/recording/{recordings[0]['id']}", fmt="json", inc="artist-credits+tags+genres") or recordings[0]
    credits = recording.get("artist-credit") or []
    artist_id = (credits[0].get("artist") or {}).get("id") if credits else None
    tags = _tags(recording)
    if artist_id and artist_id not in artists:
        artists[artist_id] = web.get(f"/artist/{artist_id}", fmt="json", inc="tags+genres")
    artist = artists.get(artist_id)
    if artist:
        tags += [t for t in _tags(artist) if t not in tags]
    return {"recording": recording, "artist_id": artist_id, "artist": artist, "tags": tags[:15]}

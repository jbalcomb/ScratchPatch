"""The song catalog: every song in James's lists, once, with the lists it's in and where its
characteristics can be looked up.

Lists come from three places, best first:
  * the API: Liked Songs (`saved_tracks`) and his own playlists (`playlist_items`), with exact URIs;
  * TSV files (the screens service's format: position, title, subtitle, track_uri, ...);
  * screen recordings already read (`screen_lists`), for lists the API won't give (Spotify-made, gifted).
A list found in more than one place is taken from the best one.

Rows read off a screen have OCR slips ("Memory onthe Run"), so a row joins an existing song when title and
artist are close enough, not only when they're equal. `resolve` then finds each song's Spotify track and
ISRC, and a song that turns out to be another song's track is merged into it.

Spotify is used only to identify songs (URI, ISRC) and later to write playlists: no Spotify content feeds the
model (PLAN.md, open question 1). Characteristics come from Deezer and MusicBrainz (links.py).

Tables (in recommender.db):
  songs        one row per song: title, artist, track_uri, isrc, release_date, duration_ms, match_score,
               then what links.py adds (deezer_id, bpm, gain, deezer_rank, mb_recording, mb_artist, tags)
  song_lists   (list_name, song_id) -> position and source (api, tsv, screens)
  song_links   raw answers from Deezer and MusicBrainz, one row per song and source
"""

import csv
import io
import json
import re
from difflib import SequenceMatcher
from pathlib import Path

from ..screens import resolve as screen_resolve
from ..screens.stitch import normal
from ..spotify.store import utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS songs (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    artist TEXT,
    track_uri TEXT UNIQUE,
    isrc TEXT,
    release_date TEXT,
    duration_ms INTEGER,
    match_score REAL,
    deezer_id INTEGER,
    bpm REAL,
    gain REAL,
    deezer_rank INTEGER,
    mb_recording TEXT,
    mb_artist TEXT,
    tags TEXT,
    resolved_at TEXT,
    linked_at TEXT
);
CREATE INDEX IF NOT EXISTS songs_isrc ON songs (isrc);

CREATE TABLE IF NOT EXISTS song_lists (
    list_name TEXT NOT NULL,
    song_id INTEGER NOT NULL REFERENCES songs (id),
    position INTEGER,
    source TEXT,
    PRIMARY KEY (list_name, song_id)
);

CREATE TABLE IF NOT EXISTS song_links (
    song_id INTEGER NOT NULL REFERENCES songs (id),
    source TEXT NOT NULL,
    fetched_at TEXT,
    raw TEXT,
    PRIMARY KEY (song_id, source)
);
"""

SAME_SONG = 0.88   # title and artist this alike: the same song read twice (OCR slips, "…" cuts)
SOURCE_RANK = {"api": 0, "tsv": 1, "screens": 2}


def ensure(db):
    db.executescript(SCHEMA)
    # Columns added after the first release. Several containers may start at once on an old database, so
    # take the write lock first and look again under it: only one of them adds each column.
    wanted = {"origin": "TEXT NOT NULL DEFAULT 'list'",  # 'list': in James's lists; 'pool': background (pool.py)
              "deezer_artist": "INTEGER"}
    if wanted.keys() <= _columns(db, "songs"):
        return
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    try:
        have = _columns(db, "songs")
        for name, spec in wanted.items():
            if name not in have:
                db.execute(f"ALTER TABLE songs ADD COLUMN {name} {spec}")
        db.commit()
    except BaseException:
        db.rollback()
        raise


def _columns(db, table):
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def artists_of(subtitle):
    """'Braxe + Falcon, Bibio, Alan Braxe' -> ['Braxe + Falcon', 'Bibio', 'Alan Braxe']."""
    return [a.strip() for a in re.split(r",\s*", subtitle or "") if a.strip()]


def _clean_title(title):
    return normal(re.sub(r"(\.\.\.|…)$", "", title or ""))


# A bracket or " - " part naming a version: "(Extended Dub Mix)", "- Hi-Lo Remix", "[Remastered 2011]", "(feat. X)".
# Only words that name a version: "(Stay With Me)" or "(Interlude)" is part of the song's name.
_VERSION_WORDS = (r"remix|mix|mixed|edit|re-edit|extended|version|remaster(?:ed)?|live|dub|mono|stereo|acoustic|"
                  r"instrumental|demo|rework|vip|feat\.?|ft\.?")
_VERSION = re.compile(r"\s*[(\[][^)\]]*\b(?:" + _VERSION_WORDS + r")\b[^)\]]*[)\]]"
                      r"|\s+-\s+.*\b(?:" + _VERSION_WORDS + r")\b.*$", re.IGNORECASE)
_CUT = re.compile(r"(\.\.\.|…)\s*$")
KEY_LENGTH = 30  # a title cut short on screen ("Some Really Long Song Ti…") still finds the whole one


def song_key(title, artist):
    """One key for every version of one song by one artist (remix, edit, extended, live, remaster).
    Only parts naming a version are dropped, so "Part 1" and "Part 2" or "(Interlude)" stay different."""
    title = _CUT.sub("", title or "")
    artist = (artists_of(artist) or [artist or ""])[0]
    base = _VERSION.sub("", title)
    base = re.sub(r"\s*[(\[][^)\]]*$", "", base) or base  # a bracket the cut left open
    return normal(artist) or artist.strip().lower(), (normal(base) or base.strip().lower())[:KEY_LENGTH]


def similarity(title_a, artist_a, title_b, artist_b, prefix=True):
    """0..1, 0.7 title + 0.3 best artist pair. A title cut short matches on its start (prefix=False: it
    doesn't; for a whole title against a pool song, so "Song" isn't "Song (Extended Mix)")."""
    ta, tb = _clean_title(title_a), _clean_title(title_b)
    if not ta or not tb:
        return 0.0
    short, long_ = sorted((ta, tb), key=len)
    if prefix and len(short) >= 8 and long_.startswith(short):
        title = 1.0
    else:
        title = SequenceMatcher(None, ta, tb, autojunk=False).ratio()
    names_a = [normal(a) for a in artists_of(artist_a)] or [""]
    names_b = [normal(b) for b in artists_of(artist_b)] or [""]
    artist = max(SequenceMatcher(None, a, b, autojunk=False).ratio() for a in names_a for b in names_b)
    score = 0.7 * title + 0.3 * artist
    da, db_ = re.findall(r"\d+", ta), re.findall(r"\d+", tb)
    if da and db_ and da != db_:  # "Part 1" and "Part 2" are different songs
        score = min(score, SAME_SONG - 0.01)
    return score


def find_song(db, title, artist, track_uri=None, exclude=()):
    """The id of the song this row is, or None. `exclude`: songs already placed in the same list (a list
    holds a song once, so a close match there is a different song)."""
    if track_uri:
        row = db.execute("SELECT id FROM songs WHERE track_uri = ?", (track_uri,)).fetchone()
        if row:
            return row["id"]
    best, best_score = None, 0.0
    want = _clean_title(title)
    cut = bool(_CUT.search(title or ""))
    for row in db.execute("SELECT id, title, artist, track_uri, origin FROM songs"):  # pool songs too: a list can add one
        if row["id"] in exclude or (track_uri and row["track_uri"] and row["track_uri"] != track_uri):
            continue
        if SequenceMatcher(None, want, _clean_title(row["title"])).real_quick_ratio() < 0.6:
            continue
        s = similarity(title, artist, row["title"], row["artist"], prefix=cut or row["origin"] != "pool")
        if s > best_score:
            best, best_score = row["id"], s
    return best if best_score >= SAME_SONG else None


def add_list(db, name, source, rows):
    """Replace list `name` with rows [{title, artist, track_uri}] (in order). Returns (rows, new songs)."""
    db.execute("DELETE FROM song_lists WHERE list_name = ?", (name,))
    new = 0
    placed = set()
    for position, r in enumerate(rows, 1):
        title, artist, uri = (r.get("title") or "").strip(), (r.get("artist") or "").strip(), r.get("track_uri") or None
        if not title:
            continue
        song_id = find_song(db, title, artist, uri, placed)
        if song_id is None:
            song_id = db.execute("INSERT INTO songs (title, artist, track_uri) VALUES (?, ?, ?)",
                                 (title, artist, uri)).lastrowid
            new += 1
        else:
            # A pool song joining a list gets linked like a list song (pool.build set linked_at without linking).
            db.execute("""UPDATE songs SET track_uri = COALESCE(track_uri, ?), origin = 'list',
                          linked_at = CASE WHEN origin = 'pool' THEN NULL ELSE linked_at END,
                          resolved_at = CASE WHEN origin = 'pool' THEN NULL ELSE resolved_at END
                          WHERE id = ?""", (uri, song_id))
        placed.add(song_id)
        db.execute("INSERT OR IGNORE INTO song_lists (list_name, song_id, position, source) VALUES (?, ?, ?, ?)",
                   (name, song_id, position, source))
    return len(rows), new


def read_tsv(path):
    """A list TSV (screens format) -> (list name from the file name, rows)."""
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig")
    rows = [{"title": r.get("title"), "artist": r.get("subtitle") or r.get("artist"), "track_uri": r.get("track_uri")}
            for r in csv.DictReader(io.StringIO(text), delimiter="\t")]
    return path.stem, rows


def _table_exists(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,)).fetchone() is not None


def lists_in_store(db):
    """{list name: (source, rows)} from the API tables and from screen recordings."""
    found = {}
    if _table_exists(db, "screen_lists"):
        for r in db.execute("SELECT list_name, title, subtitle, track_uri FROM screen_lists "
                            "WHERE service = 'spotify' ORDER BY list_name, position"):
            found.setdefault(r["list_name"], ("screens", []))[1].append(
                {"title": r["title"], "artist": r["subtitle"], "track_uri": r["track_uri"]})
    api = {}
    if _table_exists(db, "saved_tracks"):
        liked = db.execute("""SELECT s.uri, t.name, t.artists FROM saved_tracks s JOIN tracks t ON t.uri = s.uri
                              WHERE s.removed_at IS NULL ORDER BY s.added_at DESC""").fetchall()
        if liked:
            api["Liked Songs"] = liked
        for p in db.execute("SELECT id, name FROM playlists WHERE items_synced_snapshot IS NOT NULL"):
            items = db.execute("""SELECT i.uri, t.name, t.artists FROM playlist_items i JOIN tracks t ON t.uri = i.uri
                                  WHERE i.playlist_id = ? ORDER BY i.position""", (p["id"],)).fetchall()
            if items:
                api[p["name"]] = items
    for name, items in api.items():
        found[name] = ("api", [{"title": r["name"],
                                "artist": ", ".join(a["name"] for a in json.loads(r["artists"] or "[]")),
                                "track_uri": r["uri"]} for r in items])
    return found


def gather(db, tsv_paths=()):
    """Every list, each from its best source. -> {name: (source, rows)}"""
    lists = lists_in_store(db)
    for path in tsv_paths:
        name, rows = read_tsv(path)
        key = _same_name(name, lists) or name
        if key not in lists or SOURCE_RANK["tsv"] < SOURCE_RANK[lists[key][0]]:
            lists[key] = ("tsv", rows)
    return lists


def _same_name(name, lists):
    """'kmt-beast-mode' and 'KMT - Beast Mode' are the same list."""
    want = normal(name)
    return next((n for n in lists if normal(n) == want), None)


def build_lists(db, tsv_paths=()):
    """Load every list into the catalog. -> [(name, source, rows, new songs)]"""
    ensure(db)
    report = []
    for name, (source, rows) in sorted(gather(db, tsv_paths).items()):
        count, new = add_list(db, name, source, rows)
        report.append((name, source, count, new))
    db.commit()
    return report


# --- Spotify: identify each song (URI, ISRC) ---

def resolve(db, client, spotify_store, *, again=False, say=print):
    """Find the Spotify track and ISRC of each song. -> (matched, unmatched)."""
    ensure(db)
    where = "1" if again else "(track_uri IS NULL OR isrc IS NULL)"
    songs = db.execute(f"SELECT * FROM songs WHERE origin = 'list' AND {where} ORDER BY id").fetchall()
    matched = unmatched = 0
    for n, song in enumerate(songs, 1):
        track = _known_track(db, client, song["track_uri"]) if song["track_uri"] and not again else None
        score = 1.0 if track else 0.0
        if track is None:
            track, score = _search(client, song["title"], artists_of(song["artist"]))
        if track is None or score < screen_resolve.ACCEPT:
            db.execute("UPDATE songs SET match_score = ?, resolved_at = ? WHERE id = ?",
                       (round(score, 3), utc(), song["id"]))
            db.commit()  # each song on its own: other containers share this database
            unmatched += 1
            continue
        spotify_store.upsert_track(track)
        _set_track(db, song["id"], track, score)
        db.commit()
        matched += 1
        if n % 50 == 0:
            say(f"  {n}/{len(songs)} looked up")
    db.commit()
    return matched, unmatched


def _known_track(db, client, uri):
    row = db.execute("SELECT raw FROM tracks WHERE uri = ?", (uri,)).fetchone() if _table_exists(db, "tracks") else None
    track = json.loads(row["raw"]) if row and row["raw"] else None
    if track and (track.get("external_ids") or {}).get("isrc"):
        return track
    if uri.startswith("spotify:track:"):
        return client.get(f"/tracks/{uri.rsplit(':', 1)[1]}")
    return None


def _search(client, title, artists):
    best, best_score = None, 0.0
    artist = artists[0] if artists else ""
    for q in (screen_resolve.query(title, artists), f"{title} {artist}".strip()):
        found = (client.get("/search", q=q, type="track", limit=5) or {}).get("tracks", {}).get("items", [])
        for track in found:
            s = screen_resolve.score(title, artists, track)
            if s > best_score:
                best, best_score = track, s
        if best_score >= 0.9:
            break
    return best, best_score


def _set_track(db, song_id, track, score):
    """Give the song its Spotify identity; if another song already has that track, merge into it."""
    other = db.execute("SELECT id FROM songs WHERE track_uri = ? AND id != ?", (track["uri"], song_id)).fetchone()
    if other:
        merge(db, song_id, other["id"])
        song_id = other["id"]
    album = track.get("album") or {}
    db.execute("""UPDATE songs SET title = ?, artist = ?, track_uri = ?, isrc = ?, release_date = ?,
                  duration_ms = ?, match_score = ?, resolved_at = ? WHERE id = ?""",
               (track.get("name"), ", ".join(a.get("name", "") for a in track.get("artists", [])), track["uri"],
                (track.get("external_ids") or {}).get("isrc"), album.get("release_date"), track.get("duration_ms"),
                round(score, 3), utc(), song_id))


def merge(db, from_id, into_id):
    """Song `from_id` is really `into_id`: move its list places over and drop it."""
    for r in db.execute("SELECT * FROM song_lists WHERE song_id = ?", (from_id,)).fetchall():
        db.execute("INSERT OR IGNORE INTO song_lists (list_name, song_id, position, source) VALUES (?, ?, ?, ?)",
                   (r["list_name"], into_id, r["position"], r["source"]))
    for table in ("song_lists", "song_links", "song_audio", "song_pool"):  # nothing may outlive the song:
        if _table_exists(db, table):                                     # ids can be reused
            db.execute(f"DELETE FROM {table} WHERE song_id = ?", (from_id,))
    db.execute("DELETE FROM songs WHERE id = ?", (from_id,))


# --- output ---

COLUMNS = ["song_id", "title", "artist", "lists", "track_uri", "isrc", "release_date", "duration_s", "bpm",
           "gain_db", "deezer_id", "deezer_rank", "mb_recording", "tags", "match_score"]
MOODS = ["danceable", "happy", "sad", "aggressive", "relaxed", "party", "acoustic", "electronic", "voice"]
AUDIO_COLUMNS = ["tempo", "key", "loudness_lufs"] + MOODS + ["top_genres"]


def to_tsv(db, genre_labels=(), origin="list"):
    """The catalog, one row per song. Once `taste features` has run, the audio columns are filled too
    (tempo measured from the preview, key, loudness, moods 0..1, the 3 strongest Discogs styles)."""
    from .audio import ensure as ensure_audio, top_genres
    ensure_audio(db)
    out = io.StringIO()
    writer = csv.writer(out, delimiter="\t", lineterminator="\n")
    writer.writerow(COLUMNS + AUDIO_COLUMNS)
    for s in db.execute("""SELECT s.*, (SELECT GROUP_CONCAT(list_name, '; ') FROM
                               (SELECT list_name FROM song_lists l WHERE l.song_id = s.id ORDER BY list_name)) AS lists,
                               a.bpm AS a_bpm, a.musical_key, a.mode, a.loudness, a.moods, a.genres
                           FROM songs s LEFT JOIN song_audio a ON a.song_id = s.id
                           WHERE s.origin = ? ORDER BY s.id""", (origin,)):
        tags = ", ".join(json.loads(s["tags"])) if s["tags"] else ""
        moods = json.loads(s["moods"]) if s["moods"] else {}
        genres = ", ".join(f"{name} {score:g}" for name, score in top_genres(s["genres"], list(genre_labels))) \
            if s["genres"] else ""
        writer.writerow([s["id"], s["title"], s["artist"], s["lists"] or "", s["track_uri"] or "", s["isrc"] or "",
                         s["release_date"] or "", round(s["duration_ms"] / 1000) if s["duration_ms"] else "",
                         _num(s["bpm"]), _num(s["gain"]), s["deezer_id"] or "", s["deezer_rank"] or "",
                         s["mb_recording"] or "", tags, _num(s["match_score"]),
                         _num(s["a_bpm"]), f"{s['musical_key']} {s['mode']}" if s["musical_key"] else "",
                         _num(s["loudness"])] + [_num(moods.get(m)) for m in MOODS] + [genres])
    return out.getvalue()


def _num(value):
    return "" if value is None else f"{value:g}"


def summary(db):
    """Counts for `taste status`: songs, how many are identified and linked, and list overlaps."""
    ensure(db)
    one = lambda sql: db.execute(sql).fetchone()[0]  # noqa: E731
    lists = "FROM songs WHERE origin = 'list'"
    lines = [f"{one(f'SELECT COUNT(*) {lists}')} songs; "
             f"{one(f'SELECT COUNT(*) {lists} AND track_uri IS NOT NULL')} with a Spotify track, "
             f"{one(f'SELECT COUNT(*) {lists} AND isrc IS NOT NULL')} with an ISRC, "
             f"{one(f'SELECT COUNT(*) {lists} AND deezer_id IS NOT NULL')} on Deezer, "
             f"{one(f'SELECT COUNT(*) {lists} AND bpm IS NOT NULL')} with a BPM, "
             f"{one(f'SELECT COUNT(*) {lists} AND mb_recording IS NOT NULL')} on MusicBrainz"]
    pool = one("SELECT COUNT(*) FROM songs WHERE origin = 'pool'")
    if pool:
        lines.append(f"{pool} songs in the background pool")
    names = [r[0] for r in db.execute("SELECT list_name FROM song_lists GROUP BY list_name ORDER BY list_name")]
    for name in names:
        n = one(f"SELECT COUNT(*) FROM song_lists WHERE list_name = {_q(name)}")
        overlaps = []
        for other in names:
            if other == name:
                continue
            both = one(f"""SELECT COUNT(*) FROM song_lists a JOIN song_lists b ON a.song_id = b.song_id
                           WHERE a.list_name = {_q(name)} AND b.list_name = {_q(other)}""")
            if both:
                overlaps.append(f"{both} also in {other}")
        source = db.execute("SELECT source FROM song_lists WHERE list_name = ? LIMIT 1", (name,)).fetchone()[0]
        lines.append(f"  {name} ({source}): {n} songs" + (f"; {', '.join(overlaps)}" if overlaps else ""))
    return "\n".join(lines)


def _q(text):
    return "'" + text.replace("'", "''") + "'"

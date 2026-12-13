"""SQLite store for everything captured from Spotify.

Nothing is thrown away while we work out which signals matter for the model: every
row that came from the API keeps its full JSON in `raw`, so a column can be added later
with json_extract.

All times are UTC, stored as 'YYYY-MM-DDTHH:MM:SS.mmmZ' so they sort as text.

Tables, by what they're for:

  plays              one row per play. `source` says where it came from:
                       'recent'  GET /me/player/recently-played (no device, no skip flag)
                       'export'  the Extended Streaming History export (platform, ms_played,
                                 reason_start/end, skipped, shuffle, offline)
                     A play can be in both; step 2 decides how to merge them.
  segments           what the player poller saw: one row per stretch of the same track on
                     the same device. Gives device name/type, how far into the track it got
                     and how it ended, which recently-played doesn't. See view `segment_plays`.
  tracks, artists    metadata for every URI seen (genres come with artists)
  top_items          daily snapshots of top tracks/artists for each time range
  saved_tracks       Liked Songs, with when each was added and (if so) removed
  followed_artists   same idea for followed artists
  playlists, playlist_items   your playlists and their contents (own playlists only:
                     since February 2026 the API returns items only for playlists you own)
  state              small key/value pairs: cursors, last run times
"""

import json
import sqlite3
from pathlib import Path
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS plays (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    played_at TEXT NOT NULL,
    track_uri TEXT,
    track_name TEXT,
    artist_name TEXT,
    album_name TEXT,
    ms_played INTEGER,
    context_uri TEXT,
    platform TEXT,
    device_name TEXT,
    device_type TEXT,
    reason_start TEXT,
    reason_end TEXT,
    skipped INTEGER,
    shuffle INTEGER,
    offline INTEGER,
    raw TEXT,
    UNIQUE (source, played_at, track_uri)
);
CREATE INDEX IF NOT EXISTS plays_time ON plays (played_at);
CREATE INDEX IF NOT EXISTS plays_track ON plays (track_uri);

CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY,
    track_uri TEXT,
    item_type TEXT,
    duration_ms INTEGER,
    device_id TEXT,
    device_name TEXT,
    device_type TEXT,
    context_uri TEXT,
    shuffle INTEGER,
    repeat TEXT,
    volume INTEGER,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    first_progress_ms INTEGER,
    last_progress_ms INTEGER,
    playing_polls INTEGER NOT NULL DEFAULT 0,
    paused_polls INTEGER NOT NULL DEFAULT 0,
    closed INTEGER NOT NULL DEFAULT 0,
    ended_by TEXT
);
CREATE INDEX IF NOT EXISTS segments_time ON segments (first_seen);

CREATE VIEW IF NOT EXISTS segment_plays AS
SELECT s.*,
       CASE WHEN s.duration_ms > 0 THEN 1.0 * s.last_progress_ms / s.duration_ms END AS fraction_heard,
       t.name AS track_name,
       json_extract(t.artists, '$[0].name') AS artist_name
FROM segments s LEFT JOIN tracks t ON t.uri = s.track_uri;

CREATE TABLE IF NOT EXISTS tracks (
    uri TEXT PRIMARY KEY,
    name TEXT,
    artists TEXT,
    album_uri TEXT,
    album_name TEXT,
    release_date TEXT,
    duration_ms INTEGER,
    explicit INTEGER,
    raw TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS artists (
    uri TEXT PRIMARY KEY,
    name TEXT,
    genres TEXT,
    raw TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS top_items (
    taken_on TEXT NOT NULL,
    kind TEXT NOT NULL,
    time_range TEXT NOT NULL,
    rank INTEGER NOT NULL,
    uri TEXT NOT NULL,
    PRIMARY KEY (taken_on, kind, time_range, rank)
);

CREATE TABLE IF NOT EXISTS saved_tracks (
    uri TEXT PRIMARY KEY,
    added_at TEXT,
    first_seen TEXT,
    last_seen TEXT,
    removed_at TEXT
);

CREATE TABLE IF NOT EXISTS followed_artists (
    uri TEXT PRIMARY KEY,
    first_seen TEXT,
    last_seen TEXT,
    removed_at TEXT
);

CREATE TABLE IF NOT EXISTS playlists (
    id TEXT PRIMARY KEY,
    name TEXT,
    owner_id TEXT,
    public INTEGER,
    collaborative INTEGER,
    snapshot_id TEXT,
    items_total INTEGER,
    items_synced_snapshot TEXT,
    raw TEXT,
    last_seen TEXT
);

CREATE TABLE IF NOT EXISTS playlist_items (
    playlist_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    uri TEXT,
    added_at TEXT,
    added_by TEXT,
    PRIMARY KEY (playlist_id, position)
);

CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""


def utc(value=None):
    """A datetime, epoch ms, or ISO string -> 'YYYY-MM-DDTHH:MM:SS.mmmZ'. No argument: now."""
    if value is None:
        dt = datetime.now(timezone.utc)
    elif isinstance(value, (int, float)):
        dt = datetime.fromtimestamp(value / 1000, timezone.utc)
    elif isinstance(value, datetime):
        dt = value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    else:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        dt = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def to_ms(iso):
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)


class Store:
    def __init__(self, path):
        self.path = Path(path)
        # Several containers share this file (capture, screens, taste runs): wait for a lock rather than fail.
        self.db = sqlite3.connect(path, timeout=300)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)

    def commit(self):
        self.db.commit()

    def close(self):
        self.db.commit()
        self.db.close()

    # --- state ---

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set(self, key, value):
        self.db.execute("INSERT INTO state (key, value) VALUES (?, ?) "
                        "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, json.dumps(value)))

    # --- metadata ---

    def upsert_track(self, track):
        """Store a track object (full or simplified). Returns its URI, or None for a local/unavailable one."""
        if not track or not track.get("uri"):
            return None
        album = track.get("album") or {}
        artists = [{"uri": a.get("uri"), "name": a.get("name")} for a in track.get("artists", [])]
        self.db.execute(
            """INSERT INTO tracks (uri, name, artists, album_uri, album_name, release_date, duration_ms,
                                   explicit, raw, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (uri) DO UPDATE SET name = excluded.name, artists = excluded.artists,
                   album_uri = COALESCE(excluded.album_uri, album_uri),
                   album_name = COALESCE(excluded.album_name, album_name),
                   release_date = COALESCE(excluded.release_date, release_date),
                   duration_ms = excluded.duration_ms, explicit = excluded.explicit,
                   raw = excluded.raw, updated_at = excluded.updated_at""",
            (track["uri"], track.get("name"), json.dumps(artists), album.get("uri"), album.get("name"),
             album.get("release_date"), track.get("duration_ms"), _bool(track.get("explicit")),
             json.dumps(track), utc()))
        return track["uri"]

    def upsert_artist(self, artist):
        """Full artist objects carry genres; simplified ones (inside tracks) don't, so never blank them."""
        self.db.execute(
            """INSERT INTO artists (uri, name, genres, raw, updated_at) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (uri) DO UPDATE SET name = excluded.name,
                   genres = COALESCE(excluded.genres, genres), raw = excluded.raw,
                   updated_at = excluded.updated_at""",
            (artist["uri"], artist.get("name"),
             json.dumps(artist["genres"]) if "genres" in artist else None, json.dumps(artist), utc()))
        return artist["uri"]

    # --- plays ---

    def add_play(self, source, played_at, track_uri, **fields):
        """Insert one play; returns True if it was new."""
        columns = ["source", "played_at", "track_uri"] + list(fields)
        values = [source, utc(played_at), track_uri] + [
            json.dumps(v) if isinstance(v, (dict, list)) else _bool(v) for v in fields.values()]
        cursor = self.db.execute(
            f"INSERT OR IGNORE INTO plays ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
            values)
        return cursor.rowcount == 1

    # --- segments (player poller) ---

    def open_segment(self):
        return self.db.execute("SELECT * FROM segments WHERE closed = 0 ORDER BY id DESC LIMIT 1").fetchone()

    def start_segment(self, seen_at, **fields):
        columns = ["first_seen", "last_seen"] + list(fields)
        values = [seen_at, seen_at] + list(fields.values())
        self.db.execute(f"INSERT INTO segments ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                        values)

    def extend_segment(self, segment_id, seen_at, progress_ms, playing, **changes):
        sets = ["last_seen = ?", "last_progress_ms = MAX(COALESCE(last_progress_ms, 0), ?)",
                "playing_polls = playing_polls + ?", "paused_polls = paused_polls + ?"]
        values = [seen_at, progress_ms, 1 if playing else 0, 0 if playing else 1]
        for key, value in changes.items():
            sets.append(f"{key} = ?")
            values.append(value)
        self.db.execute(f"UPDATE segments SET {', '.join(sets)} WHERE id = ?", values + [segment_id])

    def close_segment(self, segment_id, ended_by):
        self.db.execute("UPDATE segments SET closed = 1, ended_by = ? WHERE id = ?", (ended_by, segment_id))

    # --- library snapshots ---

    def replace_top(self, taken_on, kind, time_range, uris):
        self.db.execute("DELETE FROM top_items WHERE taken_on = ? AND kind = ? AND time_range = ?",
                        (taken_on, kind, time_range))
        self.db.executemany("INSERT INTO top_items VALUES (?, ?, ?, ?, ?)",
                            [(taken_on, kind, time_range, rank, uri) for rank, uri in enumerate(uris, 1)])

    def sync_set(self, table, rows, seen_at):
        """Mark `rows` ({uri: added_at or None}) present in `table`; mark missing ones removed.

        Returns (added, removed) counts.
        """
        existing = {r["uri"]: r["removed_at"] for r in self.db.execute(f"SELECT uri, removed_at FROM {table}")}
        added = removed = 0
        has_added_at = table == "saved_tracks"
        for uri, added_at in rows.items():
            if uri not in existing or existing[uri] is not None:
                added += 1
            if has_added_at:
                self.db.execute(
                    """INSERT INTO saved_tracks (uri, added_at, first_seen, last_seen) VALUES (?, ?, ?, ?)
                       ON CONFLICT (uri) DO UPDATE SET added_at = excluded.added_at,
                           last_seen = excluded.last_seen, removed_at = NULL""",
                    (uri, added_at and utc(added_at), seen_at, seen_at))
            else:
                self.db.execute(
                    f"""INSERT INTO {table} (uri, first_seen, last_seen) VALUES (?, ?, ?)
                        ON CONFLICT (uri) DO UPDATE SET last_seen = excluded.last_seen, removed_at = NULL""",
                    (uri, seen_at, seen_at))
        for uri, removed_at in existing.items():
            if uri not in rows and removed_at is None:
                self.db.execute(f"UPDATE {table} SET removed_at = ? WHERE uri = ?", (seen_at, uri))
                removed += 1
        return added, removed

    def upsert_playlist(self, playlist, seen_at):
        owner = playlist.get("owner") or {}
        items = playlist.get("items") or playlist.get("tracks") or {}
        self.db.execute(
            """INSERT INTO playlists (id, name, owner_id, public, collaborative, snapshot_id, items_total, raw,
                                      last_seen)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT (id) DO UPDATE SET name = excluded.name, owner_id = excluded.owner_id,
                   public = excluded.public, collaborative = excluded.collaborative,
                   snapshot_id = excluded.snapshot_id, items_total = excluded.items_total,
                   raw = excluded.raw, last_seen = excluded.last_seen""",
            (playlist["id"], playlist.get("name"), owner.get("id"), _bool(playlist.get("public")),
             _bool(playlist.get("collaborative")), playlist.get("snapshot_id"), items.get("total"),
             json.dumps(playlist), seen_at))

    def playlist_needs_items(self, playlist_id):
        row = self.db.execute("SELECT snapshot_id, items_synced_snapshot FROM playlists WHERE id = ?",
                              (playlist_id,)).fetchone()
        return row is not None and row["snapshot_id"] != row["items_synced_snapshot"]

    def replace_playlist_items(self, playlist_id, snapshot_id, entries):
        self.db.execute("DELETE FROM playlist_items WHERE playlist_id = ?", (playlist_id,))
        self.db.executemany("INSERT INTO playlist_items VALUES (?, ?, ?, ?, ?)",
                            [(playlist_id, pos, uri, added_at and utc(added_at), added_by)
                             for pos, (uri, added_at, added_by) in enumerate(entries)])
        self.db.execute("UPDATE playlists SET items_synced_snapshot = ? WHERE id = ?", (snapshot_id, playlist_id))

    # --- reporting ---

    def summary(self):
        counts = {}
        for table in ("tracks", "artists", "segments", "top_items", "saved_tracks", "followed_artists",
                      "playlists", "playlist_items"):
            counts[table] = self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        for row in self.db.execute("SELECT source, COUNT(*) n, MIN(played_at) first, MAX(played_at) last "
                                   "FROM plays GROUP BY source"):
            counts[f"plays ({row['source']})"] = f"{row['n']}  {row['first']} .. {row['last']}"
        return counts


def _bool(value):
    return int(value) if isinstance(value, bool) else value

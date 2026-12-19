"""Tables for lists read from screen recordings, in the same recommender.db as the Spotify capture.

  screen_captures   one row per video read: app, list name, file hash (a video is read once unless
                    --again), frame counts, warnings
  screen_items      the rows of each list in order. title/subtitle as read; for Spotify, track_uri
                    once `resolve` has matched it (and the track's metadata goes into `tracks`).
                    `frames` is how many frames the row was read in: 1 means check it.
"""

import json

from ..spotify.store import utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS screen_captures (
    id INTEGER PRIMARY KEY,
    service TEXT NOT NULL,
    list_name TEXT NOT NULL,
    video TEXT,
    sha256 TEXT,
    recorded_at TEXT,
    read_at TEXT NOT NULL,
    frames_sampled INTEGER,
    frames_read INTEGER,
    items INTEGER,
    warnings TEXT
);
CREATE INDEX IF NOT EXISTS screen_captures_sha ON screen_captures (sha256);

CREATE TABLE IF NOT EXISTS screen_items (
    capture_id INTEGER NOT NULL REFERENCES screen_captures (id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    title TEXT,
    subtitle TEXT,
    fields TEXT,
    confidence REAL,
    frames INTEGER,
    readings TEXT,
    track_uri TEXT,
    resolve_score REAL,
    PRIMARY KEY (capture_id, position)
);

CREATE VIEW IF NOT EXISTS screen_lists AS
SELECT c.id AS capture_id, c.service, c.list_name, c.read_at, i.position, i.title, i.subtitle,
       i.track_uri, i.frames, i.confidence
FROM screen_captures c JOIN screen_items i ON i.capture_id = c.id
WHERE c.id = (SELECT MAX(id) FROM screen_captures c2
              WHERE c2.service = c.service AND c2.list_name = c.list_name);
"""


def ensure(db):
    db.executescript(SCHEMA)


def already_read(db, sha256):
    return db.execute("SELECT id, list_name FROM screen_captures WHERE sha256 = ? ORDER BY id DESC",
                      (sha256,)).fetchone()


def save(db, capture, rows):
    """capture: dict of screen_captures columns. rows: [(Item, stitch.Row)]. Returns the capture id."""
    cursor = db.execute(
        """INSERT INTO screen_captures (service, list_name, video, sha256, recorded_at, read_at,
                                        frames_sampled, frames_read, items, warnings)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (capture["service"], capture["list_name"], capture.get("video"), capture.get("sha256"),
         capture.get("recorded_at"), utc(), capture.get("frames_sampled"), capture.get("frames_read"),
         len(rows), json.dumps(capture.get("warnings") or [])))
    capture_id = cursor.lastrowid
    db.executemany(
        "INSERT INTO screen_items (capture_id, position, title, subtitle, fields, confidence, frames, readings) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        [(capture_id, position, item.title, item.subtitle, json.dumps(item.fields), round(item.conf, 1),
          len(row.frames), json.dumps(sorted({f"{i.title} | {i.subtitle}" for i, _ in row.readings})))
         for position, (item, row) in enumerate(rows, 1)])
    return capture_id


def items(db, capture_id):
    return db.execute("SELECT * FROM screen_items WHERE capture_id = ? ORDER BY position",
                      (capture_id,)).fetchall()

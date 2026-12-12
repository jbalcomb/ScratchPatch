"""Context and feedback events, in the same SQLite file as the Spotify capture.

Everything is a timestamped raw event. Nothing here decides what a context *means*:
classify.py works that out when asked, so the rules can change and be re-run over
old data. All times are UTC 'YYYY-MM-DDTHH:MM:SS.mmmZ', the same as `segments`, so
they join and sort as text.

  boosts            one row per tap of the boost button: the track playing then, how far
                    into it, the device, the open `segments` row, and `amount` (default 1).
                    Several taps on one play = how much you liked it.
  locations         phone location reports (OwnTracks): lat/lon, accuracy, speed, Wi-Fi
                    (`conn` w/m/o, SSID when the phone sends it), regions it's in
  region_events     OwnTracks region enter/leave (e.g. Home, Gym)
  wifi_events       Wi-Fi connect/disconnect from anything else that can POST (Tasker,
                    MacroDroid, Home Assistant); optional, OwnTracks covers most of it
  machine_sessions  activity agent heartbeats folded into stretches: machine X was
                    active (or idle) from started_at to last_seen
"""

import json
import sqlite3

from ..spotify.store import to_ms, utc

SCHEMA = """
CREATE TABLE IF NOT EXISTS boosts (
    id INTEGER PRIMARY KEY,
    boosted_at TEXT NOT NULL,
    amount INTEGER NOT NULL DEFAULT 1,
    track_uri TEXT,
    track_name TEXT,
    artist_name TEXT,
    progress_ms INTEGER,
    duration_ms INTEGER,
    device_name TEXT,
    device_type TEXT,
    context_uri TEXT,
    segment_id INTEGER,
    source TEXT,
    seen_by TEXT,
    context TEXT,
    note TEXT
);
CREATE INDEX IF NOT EXISTS boosts_time ON boosts (boosted_at);
CREATE INDEX IF NOT EXISTS boosts_track ON boosts (track_uri);

CREATE TABLE IF NOT EXISTS locations (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    received_at TEXT NOT NULL,
    device TEXT,
    lat REAL NOT NULL,
    lon REAL NOT NULL,
    acc_m REAL,
    vel_kmh REAL,
    batt INTEGER,
    conn TEXT,
    ssid TEXT,
    bssid TEXT,
    trigger TEXT,
    inregions TEXT,
    raw TEXT,
    UNIQUE (device, at)
);
CREATE INDEX IF NOT EXISTS locations_time ON locations (at);

CREATE TABLE IF NOT EXISTS region_events (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    device TEXT,
    event TEXT NOT NULL,
    region TEXT,
    raw TEXT,
    UNIQUE (device, at, event, region)
);

CREATE TABLE IF NOT EXISTS wifi_events (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    device TEXT,
    connected INTEGER NOT NULL,
    ssid TEXT,
    bssid TEXT,
    source TEXT
);
CREATE INDEX IF NOT EXISTS wifi_time ON wifi_events (at);

CREATE TABLE IF NOT EXISTS machine_sessions (
    id INTEGER PRIMARY KEY,
    machine TEXT NOT NULL,
    state TEXT NOT NULL,
    app TEXT,
    started_at TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    heartbeats INTEGER NOT NULL DEFAULT 1,
    idle_s INTEGER
);
CREATE INDEX IF NOT EXISTS machine_time ON machine_sessions (machine, last_seen);

-- How much each play was boosted. Joins to `segments` (the player poll).
CREATE VIEW IF NOT EXISTS segment_boosts AS
SELECT segment_id, track_uri, SUM(amount) AS boost, COUNT(*) AS taps,
       MIN(boosted_at) AS first_boost, MAX(boosted_at) AS last_boost
FROM boosts WHERE segment_id IS NOT NULL GROUP BY segment_id, track_uri;

-- Lifetime boost total per track.
CREATE VIEW IF NOT EXISTS track_boosts AS
SELECT track_uri, MAX(track_name) AS track_name, MAX(artist_name) AS artist_name,
       SUM(amount) AS boost, COUNT(*) AS taps, COUNT(DISTINCT COALESCE(segment_id, boosted_at)) AS plays_boosted,
       MAX(boosted_at) AS last_boost
FROM boosts GROUP BY track_uri;
"""

# Heartbeats further apart than this start a new stretch (the agent sends one a minute).
SESSION_GAP_S = 5 * 60


def connect(path):
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db


def add_boost(db, *, boosted_at=None, amount=1, context=None, **fields):
    columns = ["boosted_at", "amount", "context"] + list(fields)
    values = [utc(boosted_at), int(amount), json.dumps(context) if context is not None else None] + list(
        fields.values())
    cursor = db.execute(f"INSERT INTO boosts ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
                        values)
    db.commit()
    return cursor.lastrowid


def boosts_for(db, track_uri, segment_id=None):
    """(taps on this play, total boost for this track ever)."""
    this_play = db.execute("SELECT COALESCE(SUM(amount), 0) FROM boosts WHERE segment_id = ?",
                           (segment_id,)).fetchone()[0] if segment_id is not None else 0
    total = db.execute("SELECT COALESCE(SUM(amount), 0) FROM boosts WHERE track_uri = ?", (track_uri,)).fetchone()[0]
    return this_play, total


def add_location(db, *, at, device, lat, lon, received_at=None, inregions=None, raw=None, **fields):
    columns = ["at", "received_at", "device", "lat", "lon", "inregions", "raw"] + list(fields)
    values = [utc(at), utc(received_at), device, float(lat), float(lon),
              json.dumps(inregions) if inregions is not None else None,
              json.dumps(raw) if raw is not None else None] + list(fields.values())
    cursor = db.execute(
        f"INSERT OR IGNORE INTO locations ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})", values)
    return cursor.rowcount == 1


def add_region_event(db, *, at, device, event, region, raw=None):
    db.execute("INSERT OR IGNORE INTO region_events (at, device, event, region, raw) VALUES (?, ?, ?, ?, ?)",
               (utc(at), device, event, region, json.dumps(raw) if raw is not None else None))


def add_wifi_event(db, *, at, device, connected, ssid=None, bssid=None, source=None):
    db.execute("INSERT INTO wifi_events (at, device, connected, ssid, bssid, source) VALUES (?, ?, ?, ?, ?, ?)",
               (utc(at), device, 1 if connected else 0, ssid, bssid, source))


def machine_heartbeat(db, *, machine, state, at=None, app=None, idle_s=None):
    """Extend the machine's current stretch if nothing changed, else start a new one."""
    at = utc(at)
    last = db.execute("SELECT * FROM machine_sessions WHERE machine = ? ORDER BY last_seen DESC, id DESC LIMIT 1",
                      (machine,)).fetchone()
    if (last is not None and last["state"] == state and (last["app"] or None) == (app or None)
            and 0 <= to_ms(at) - to_ms(last["last_seen"]) <= SESSION_GAP_S * 1000):
        db.execute("UPDATE machine_sessions SET last_seen = ?, heartbeats = heartbeats + 1, idle_s = ? WHERE id = ?",
                   (at, idle_s, last["id"]))
        return last["id"]
    started = at
    if state == "idle" and idle_s:
        # Idle since the last input, not since this heartbeat; the active stretch ended then.
        started = utc(to_ms(at) - int(idle_s) * 1000)
        if last is not None and last["state"] == "active" and last["last_seen"] > started:
            db.execute("UPDATE machine_sessions SET last_seen = MAX(started_at, ?) WHERE id = ?",
                       (started, last["id"]))
    cursor = db.execute(
        "INSERT INTO machine_sessions (machine, state, app, started_at, last_seen, idle_s) VALUES (?, ?, ?, ?, ?, ?)",
        (machine, state, app, started, at, idle_s))
    return cursor.lastrowid

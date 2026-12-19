"""The boost button: +1 for whatever is playing right now.

Asks Spotify what's playing (GET /me/player, the same call the capture loop makes every
30 s). If that fails or says nothing is playing, falls back to the capture loop's open
segment when it was seen playing in the last two minutes. Records the track, how far into
it, the device, the open segment (so the boost joins to that play) and the context then.
"""

import logging

from ..spotify.store import to_ms, utc
from . import classify, store

log = logging.getLogger(__name__)

SEGMENT_FRESH_MS = 2 * 60_000


class NothingPlaying(Exception):
    pass


def boost(db, client, settings, *, amount=1, source=None, note=None, now=None):
    """Record a boost. Returns a dict for the caller to show. Raises NothingPlaying."""
    now = utc(now)
    amount = max(1, min(int(amount), 5))
    seen = _from_player(client)
    segment = db.execute("SELECT * FROM segments WHERE closed = 0 ORDER BY id DESC LIMIT 1").fetchone() \
        if _has_table(db, "segments") else None

    if seen is None and segment is not None and segment["playing_polls"] \
            and to_ms(now) - to_ms(segment["last_seen"]) <= SEGMENT_FRESH_MS:
        name = db.execute("SELECT name, json_extract(artists, '$[0].name') AS artist FROM tracks WHERE uri = ?",
                          (segment["track_uri"],)).fetchone()
        seen = {"track_uri": segment["track_uri"], "track_name": name["name"] if name else None,
                "artist_name": name["artist"] if name else None, "progress_ms": segment["last_progress_ms"],
                "duration_ms": segment["duration_ms"], "device_name": segment["device_name"],
                "device_type": segment["device_type"], "context_uri": segment["context_uri"],
                "seen_by": "segment"}
    if seen is None:
        raise NothingPlaying("Nothing is playing on Spotify.")

    segment_id = segment["id"] if segment is not None and segment["track_uri"] == seen["track_uri"] else None
    context = classify.context_at(db, now, settings)
    store.add_boost(db, boosted_at=now, amount=amount, context=context, segment_id=segment_id, source=source,
                    note=note, **seen)
    this_play, total = store.boosts_for(db, seen["track_uri"], segment_id)
    return {"ok": True, "track": seen["track_name"], "artist": seen["artist_name"], "uri": seen["track_uri"],
            "amount": amount, "this_play": this_play or amount, "total": total, "context": context["label"]}


def _from_player(client):
    if client is None:
        return None
    try:
        state = client.get("/me/player")
    except Exception as error:  # signed out, network: fall back to the capture loop's view
        log.warning("boost: couldn't read the player (%s); using the last poll", error)
        return None
    item = (state or {}).get("item")
    if not item or item.get("type", "track") != "track" or not state.get("is_playing"):
        return None
    device = state.get("device") or {}
    artists = item.get("artists") or [{}]
    return {"track_uri": item.get("uri"), "track_name": item.get("name"), "artist_name": artists[0].get("name"),
            "progress_ms": state.get("progress_ms"), "duration_ms": item.get("duration_ms"),
            "device_name": device.get("name"), "device_type": device.get("type"),
            "context_uri": (state.get("context") or {}).get("uri"), "seen_by": "player"}


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (name,)).fetchone() is not None

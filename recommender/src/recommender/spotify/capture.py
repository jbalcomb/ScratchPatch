"""The capture jobs. Each takes a Client and a Store, makes a few API calls and commits.

  poll_player     GET /me/player, every 30 s while something plays. Builds `segments`:
                  which device, how far into each track, and whether it was cut short.
  sync_recent     GET /me/player/recently-played, every 20 min. Only the last 50 plays are
                  ever available, so it must run more often than 50 tracks take to play.
  sync_top        GET /me/top/{tracks,artists} for all three time ranges, daily.
  sync_saved      GET /me/tracks (Liked Songs), daily.
  sync_followed   GET /me/following?type=artist, daily.
  sync_playlists  GET /me/playlists, then /playlists/{id}/items for your own playlists whose
                  snapshot_id changed, daily.

Endpoints Spotify has removed for new apps (recommendations, audio features, related
artists, batch /tracks and /artists, other users' playlist contents) are not used.
"""

import logging

from .client import Forbidden, NotFound
from .store import to_ms, utc

log = logging.getLogger(__name__)

TIME_RANGES = ("short_term", "medium_term", "long_term")
FINISHED_SLACK_MS = 10_000      # within 10 s of the end counts as played through
RESTART_SLACK_MS = 5_000        # progress going back more than this = the track restarted
STOPPED_AFTER_MS = 10 * 60_000  # nothing seen for 10 min: the open segment is over


def poll_player(client, store, now=None):
    """One look at the player. Returns True if something is playing (the caller polls faster then)."""
    now = now or utc()
    state = client.get("/me/player", additional_types="episode")
    item = (state or {}).get("item")
    current = store.open_segment()

    if current is not None and to_ms(now) - to_ms(current["last_seen"]) > STOPPED_AFTER_MS:
        store.close_segment(current["id"], "stopped")
        current = None

    if not item:
        if current is not None:
            store.close_segment(current["id"], "stopped")
        store.commit()
        return False

    uri = store.upsert_track(item) if item.get("type", "track") == "track" else item.get("uri")
    device = state.get("device") or {}
    progress = state.get("progress_ms") or 0
    playing = bool(state.get("is_playing"))
    context = (state.get("context") or {}).get("uri")

    if current is not None:
        same = current["track_uri"] == uri and current["device_id"] == device.get("id")
        restarted = same and progress + RESTART_SLACK_MS < (current["last_progress_ms"] or 0)
        if same and not restarted:
            store.extend_segment(current["id"], now, progress, playing,
                                 shuffle=_int(state.get("shuffle_state")), repeat=state.get("repeat_state"),
                                 volume=device.get("volume_percent"))
            store.commit()
            return playing
        store.close_segment(current["id"], _ended_by(current, now, current["track_uri"] == uri, restarted))

    store.start_segment(
        now, track_uri=uri, item_type=item.get("type"), duration_ms=item.get("duration_ms"),
        device_id=device.get("id"), device_name=device.get("name"), device_type=device.get("type"),
        context_uri=context, shuffle=_int(state.get("shuffle_state")), repeat=state.get("repeat_state"),
        volume=device.get("volume_percent"), first_progress_ms=progress, last_progress_ms=progress,
        playing_polls=1 if playing else 0, paused_polls=0 if playing else 1)
    store.commit()
    return playing


def _ended_by(segment, now, same_track, restarted):
    if restarted:
        return "restarted"
    if same_track:
        return "device_changed"  # same track, other device: moved, not skipped
    reached = segment["last_progress_ms"] or 0
    if segment["playing_polls"]:
        # It kept playing between our last look and now; count that time too.
        reached += to_ms(now) - to_ms(segment["last_seen"])
    duration = segment["duration_ms"] or 0
    if duration and reached >= duration - FINISHED_SLACK_MS:
        return "finished"
    return "switched"  # cut short: a skip, or picked something else


def sync_recent(client, store):
    """Add new plays from recently-played. Returns the number added."""
    after = store.get("recent_after_ms")
    page = client.get("/me/player/recently-played", limit=50, after=after)
    items = (page or {}).get("items", [])
    added = 0
    newest = after or 0
    for entry in items:
        track = entry.get("track") or {}
        uri = store.upsert_track(track)
        artists = track.get("artists") or [{}]
        if store.add_play("recent", entry["played_at"], uri,
                          track_name=track.get("name"), artist_name=artists[0].get("name"),
                          album_name=(track.get("album") or {}).get("name"),
                          context_uri=(entry.get("context") or {}).get("uri"), raw=entry):
            added += 1
        newest = max(newest, to_ms(utc(entry["played_at"])))
    if after and len(items) >= 50:
        log.warning("recently-played returned a full page of 50: some plays since the last sync may be missing")
    if newest:
        store.set("recent_after_ms", newest)
    store.set("recent_synced_at", utc())
    store.commit()
    return added


def sync_top(client, store, today=None):
    today = today or utc()[:10]
    counts = {}
    for kind in ("tracks", "artists"):
        for time_range in TIME_RANGES:
            uris = []
            for obj in client.paged(f"/me/top/{kind}", time_range=time_range, max_items=100):
                uris.append(store.upsert_track(obj) if kind == "tracks" else store.upsert_artist(obj))
            store.replace_top(today, kind, time_range, [u for u in uris if u])
            counts[f"{kind}/{time_range}"] = len(uris)
    store.set("top_synced_at", utc())
    store.commit()
    return counts


def sync_saved(client, store):
    rows = {}
    for entry in client.paged("/me/tracks"):
        uri = store.upsert_track(entry.get("track"))
        if uri:
            rows[uri] = entry.get("added_at")
    result = store.sync_set("saved_tracks", rows, utc())
    store.set("saved_synced_at", utc())
    store.commit()
    return result


def sync_followed(client, store):
    rows = {}
    page = client.get("/me/following", type="artist", limit=50)
    while page:
        artists = page.get("artists") or {}
        for artist in artists.get("items", []):
            rows[store.upsert_artist(artist)] = None
        after = (artists.get("cursors") or {}).get("after")
        if not artists.get("next") or not after:
            break
        page = client.get("/me/following", type="artist", limit=50, after=after)
    result = store.sync_set("followed_artists", rows, utc())
    store.set("followed_synced_at", utc())
    store.commit()
    return result


def sync_playlists(client, store):
    me = store.get("user_id")
    if not me:
        me = client.get("/me")["id"]
        store.set("user_id", me)
    seen_at = utc()
    synced = skipped = 0
    for playlist in client.paged("/me/playlists"):
        store.upsert_playlist(playlist, seen_at)
        own = (playlist.get("owner") or {}).get("id") == me or playlist.get("collaborative")
        if not own or not store.playlist_needs_items(playlist["id"]):
            continue
        try:
            entries = []
            for entry in client.paged(f"/playlists/{playlist['id']}/items"):
                obj = entry.get("item") or entry.get("track")  # 'item' since Feb 2026
                uri = store.upsert_track(obj) if obj and obj.get("type", "track") == "track" else (obj or {}).get("uri")
                entries.append((uri, entry.get("added_at"), (entry.get("added_by") or {}).get("id")))
            store.replace_playlist_items(playlist["id"], playlist.get("snapshot_id"), entries)
            synced += 1
        except (Forbidden, NotFound) as error:
            log.warning("playlist %s (%s): %s", playlist["id"], playlist.get("name"), error)
            skipped += 1
        store.commit()
    store.set("playlists_synced_at", utc())
    store.commit()
    return synced, skipped


def sync_library(client, store):
    """Everything that changes slowly: the daily job."""
    return {
        "top": sync_top(client, store),
        "saved (added, removed)": sync_saved(client, store),
        "followed (added, removed)": sync_followed(client, store),
        "playlists (synced, skipped)": sync_playlists(client, store),
    }


def _int(value):
    return None if value is None else int(bool(value))

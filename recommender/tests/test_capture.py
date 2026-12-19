import json

from fakes import FakeClient, player, track
from recommender.spotify import capture
from recommender.spotify.store import Store, to_ms


def store():
    return Store(":memory:")


def seq(*states):
    return FakeClient({"/me/player": list(states)})


def segments(s):
    return [dict(r) for r in s.db.execute("SELECT * FROM segment_plays ORDER BY id")]


def test_player_segments_skip_finish_and_device():
    s = store()
    client = seq(player(1, 10_000), player(1, 40_000),            # track 1, cut short
                 player(2, 5_000), player(2, 185_000),             # track 2, near the end...
                 player(3, 1_000),                                 # ...then 3 starts: finished
                 player(3, 31_000, device="d2"),                   # same track, other device
                 None)                                             # stopped
    times = ["2026-12-12T10:00:00.000Z", "2026-12-12T10:00:30.000Z", "2026-12-12T10:01:00.000Z",
             "2026-12-12T10:04:00.000Z", "2026-12-12T10:04:30.000Z", "2026-12-12T10:05:00.000Z",
             "2026-12-12T10:05:30.000Z"]
    for t in times:
        capture.poll_player(client, s, now=t)
    rows = segments(s)
    assert [r["track_uri"] for r in rows] == ["spotify:track:t1", "spotify:track:t2", "spotify:track:t3",
                                              "spotify:track:t3"]
    assert [r["ended_by"] for r in rows] == ["switched", "finished", "device_changed", "stopped"]
    assert rows[0]["device_name"] == "Device d1" and rows[0]["device_type"] == "Smartphone"
    assert rows[0]["fraction_heard"] == 0.2
    assert rows[3]["device_id"] == "d2"
    assert all(r["closed"] for r in rows)


def test_player_restart_and_pause():
    s = store()
    client = seq(player(1, 100_000), player(1, 120_000, playing=False), player(1, 2_000))
    for t in ["2026-12-12T10:00:00.000Z", "2026-12-12T10:00:30.000Z", "2026-12-12T10:01:00.000Z"]:
        capture.poll_player(client, s, now=t)
    rows = segments(s)
    assert rows[0]["ended_by"] == "restarted" and rows[0]["paused_polls"] == 1
    assert rows[1]["closed"] == 0


def test_long_gap_closes_segment():
    s = store()
    client = seq(player(1, 10_000), player(1, 20_000))
    capture.poll_player(client, s, now="2026-12-12T10:00:00.000Z")
    capture.poll_player(client, s, now="2026-12-12T11:00:00.000Z")
    assert [r["ended_by"] for r in segments(s)] == ["stopped", None]


def recent_page(*plays):
    return {"items": [{"played_at": at, "track": track(n), "context": {"uri": "spotify:playlist:p1"}}
                      for n, at in plays]}


def test_sync_recent_uses_cursor_and_dedupes():
    s = store()
    pages = [recent_page((2, "2026-12-12T10:05:00.123Z"), (1, "2026-12-12T10:01:00Z")),
             recent_page((3, "2026-12-12T10:09:00Z"), (2, "2026-12-12T10:05:00.123Z"))]
    client = FakeClient({"/me/player/recently-played": pages})
    assert capture.sync_recent(client, s) == 2
    assert capture.sync_recent(client, s) == 1
    assert client.calls[0][1]["after"] is None
    assert client.calls[1][1]["after"] == to_ms("2026-12-12T10:05:00.123Z")
    row = s.db.execute("SELECT * FROM plays WHERE track_uri = 'spotify:track:t3'").fetchone()
    assert row["played_at"] == "2026-12-12T10:09:00.000Z" and row["track_name"] == "Song 3"


def test_sync_library():
    s = store()
    artist = {"uri": "spotify:artist:a9", "name": "A9", "genres": ["shoegaze"]}
    client = FakeClient({
        "/me/top/tracks": {"items": [track(1), track(2)]},
        "/me/top/artists": {"items": [artist]},
        "/me/tracks": [{"items": [{"added_at": "2025-01-01T00:00:00Z", "track": track(1)},
                                  {"added_at": "2025-02-01T00:00:00Z", "track": track(5)}]},
                       {"items": [{"added_at": "2025-01-01T00:00:00Z", "track": track(1)}]}],
        "/me/following": {"artists": {"items": [artist], "next": None, "cursors": {"after": None}}},
        "/me": {"id": "me"},
        "/me/playlists": {"items": [
            {"id": "p1", "name": "Mine", "owner": {"id": "me"}, "snapshot_id": "s1", "items": {"total": 2}},
            {"id": "p2", "name": "Theirs", "owner": {"id": "other"}, "snapshot_id": "x", "items": {"total": 9}}]},
        "/playlists/p1/items": {"items": [{"added_at": "2025-03-01T00:00:00Z", "added_by": {"id": "me"},
                                           "item": track(7)},
                                          {"added_at": None, "track": track(8)}]},
    })
    result = capture.sync_library(client, s)
    assert result["top"]["tracks/short_term"] == 2
    assert s.db.execute("SELECT genres FROM artists WHERE uri = 'spotify:artist:a9'").fetchone()[0] == '["shoegaze"]'
    assert result["saved (added, removed)"] == (2, 0)
    assert [r[0] for r in s.db.execute("SELECT uri FROM playlist_items ORDER BY position")] == [
        "spotify:track:t7", "spotify:track:t8"]
    assert ("/playlists/p2/items", {}) not in client.calls   # others' playlists: metadata only

    # Second day: one Liked Song removed; p1 unchanged so its items aren't fetched again.
    client.routes["/playlists/p1/items"] = lambda _: (_ for _ in ()).throw(AssertionError("refetched"))
    assert capture.sync_saved(client, s) == (0, 1)
    capture.sync_playlists(client, s)
    removed = s.db.execute("SELECT uri FROM saved_tracks WHERE removed_at IS NOT NULL").fetchall()
    assert [r[0] for r in removed] == ["spotify:track:t5"]

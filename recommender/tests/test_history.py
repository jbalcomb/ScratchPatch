import json
import zipfile

from recommender.spotify.history import import_history
from recommender.spotify.store import Store

EXTENDED = [
    {"ts": "2024-05-01T08:15:00Z", "platform": "android", "ms_played": 31000, "conn_country": "US",
     "master_metadata_track_name": "Song 1", "master_metadata_album_artist_name": "Artist 1",
     "master_metadata_album_album_name": "Album 1", "spotify_track_uri": "spotify:track:t1",
     "reason_start": "trackdone", "reason_end": "fwdbtn", "shuffle": True, "skipped": True, "offline": False},
    {"ts": "2024-05-01T08:20:00Z", "platform": "windows", "ms_played": 0, "spotify_track_uri": None,
     "episode_name": "Ep", "episode_show_name": "Show", "spotify_episode_uri": "spotify:episode:e1",
     "reason_start": "clickrow", "reason_end": "endplay", "shuffle": False, "skipped": None, "offline": False},
]
ACCOUNT = [{"endTime": "2024-05-02 09:01", "artistName": "Artist 2", "trackName": "Song 2", "msPlayed": 1234}]


def test_import_zip_and_folder_idempotent(tmp_path):
    archive = tmp_path / "my_spotify_data.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("Spotify Extended Streaming History/Streaming_History_Audio_2024_0.json", json.dumps(EXTENDED))
        z.writestr("Spotify Extended Streaming History/ReadMeFirst.pdf", "x")
    folder = tmp_path / "account"
    folder.mkdir()
    (folder / "StreamingHistory_music_0.json").write_text(json.dumps(ACCOUNT))
    (folder / "Userdata.json").write_text("{}")

    s = Store(":memory:")
    assert import_history(s, archive) == (1, 2)
    assert import_history(s, archive) == (1, 0)
    assert import_history(s, folder) == (1, 1)
    rows = [dict(r) for r in s.db.execute("SELECT * FROM plays ORDER BY played_at")]
    assert rows[0]["skipped"] == 1 and rows[0]["reason_end"] == "fwdbtn" and rows[0]["platform"] == "android"
    assert rows[1]["track_uri"] == "spotify:episode:e1" and rows[1]["skipped"] is None
    assert rows[2]["played_at"] == "2024-05-02T09:01:00.000Z" and rows[2]["track_uri"] is None

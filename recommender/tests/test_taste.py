"""The song catalog. Made-up songs only."""

import json

from fakes import FakeClient, track
from recommender.cli import main
from recommender.taste import catalog, links
from recommender.taste.web import Web
from recommender.spotify.store import Store


def write_tsv(path, rows):
    lines = ["position\ttitle\tsubtitle\ttrack_uri\tframes\tconfidence\treadings"]
    lines += [f"{n}\t{t}\t{a}\t{u}\t2\t95.0\t" for n, (t, a, u) in enumerate(rows, 1)]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def store(tmp_path):
    s = Store(tmp_path / "r.db")
    catalog.ensure(s.db)
    return s


def test_ocr_slips_and_cut_titles_join_the_same_song(tmp_path):
    s = store(tmp_path)
    catalog.add_list(s.db, "Gym", "tsv", [{"title": "Memory on the Run", "artist": "Velvet Comet"},
                                         {"title": "Lantern Driftwood Echoes Forever", "artist": "Falcon, Owl"}])
    catalog.add_list(s.db, "Liked Songs", "tsv", [{"title": "Memory onthe Run", "artist": "Velvet Comet"},
                                                 {"title": "Lantern Driftwood Ec…", "artist": "Falcon"},
                                                 {"title": "Harbor Lights", "artist": "Velvet Comet"}])
    assert s.db.execute("SELECT COUNT(*) FROM songs").fetchone()[0] == 3
    both = s.db.execute("SELECT COUNT(*) FROM song_lists a JOIN song_lists b ON a.song_id = b.song_id "
                        "WHERE a.list_name = 'Gym' AND b.list_name = 'Liked Songs'").fetchone()[0]
    assert both == 2


def test_numbered_parts_and_songs_in_one_list_stay_apart(tmp_path):
    s = store(tmp_path)
    catalog.add_list(s.db, "Lab", "tsv", [{"title": "Night Drive Part 1", "artist": "Orchid"},
                                         {"title": "Night Drive Part 2", "artist": "Orchid"},
                                         {"title": "Static Bloom", "artist": "Orchid"},
                                         {"title": "Static Bloom", "artist": "Orchid"}])
    assert s.db.execute("SELECT COUNT(*) FROM songs").fetchone()[0] == 4


def test_api_lists_win_over_screen_and_tsv_copies(tmp_path):
    s = store(tmp_path)
    s.upsert_track(track(1))
    s.sync_set("saved_tracks", {"spotify:track:t1": "2026-01-01T00:00:00Z"}, "2026-12-12T00:00:00.000Z")
    tsv = write_tsv(tmp_path / "liked songs.tsv", [("Song 1", "Artist 1", ""), ("Other", "Someone", "")])
    lists = catalog.gather(s.db, [tsv])
    assert lists["Liked Songs"][0] == "api"
    assert [r["track_uri"] for r in lists["Liked Songs"][1]] == ["spotify:track:t1"]


def test_resolve_finds_track_and_isrc_and_merges_duplicates(tmp_path):
    s = store(tmp_path)
    t = track(7)
    t["name"], t["artists"][0]["name"] = "Copper Tide", "Juniper Echo"
    t["external_ids"] = {"isrc": "XXA112600007"}
    catalog.add_list(s.db, "Lab", "tsv", [{"title": "Copper Tide", "artist": "Juniper Echo"}])
    catalog.add_list(s.db, "Gym", "tsv", [{"title": "Copper Tlde (Extended)", "artist": "Juniper Ech0"}])
    assert s.db.execute("SELECT COUNT(*) FROM songs").fetchone()[0] == 2  # too different to join by text
    client = FakeClient({"/search": lambda p: {"tracks": {"items": [t]}}})
    matched, unmatched = catalog.resolve(s.db, client, s, say=lambda *_: None)
    assert (matched, unmatched) == (2, 0)
    rows = s.db.execute("SELECT * FROM songs").fetchall()
    assert len(rows) == 1 and rows[0]["isrc"] == "XXA112600007" and rows[0]["track_uri"] == "spotify:track:t7"
    assert {r[0] for r in s.db.execute("SELECT list_name FROM song_lists")} == {"Lab", "Gym"}


def test_resolve_leaves_poor_matches_alone(tmp_path):
    s = store(tmp_path)
    catalog.add_list(s.db, "Lab", "tsv", [{"title": "Quiet Harbor", "artist": "Nobody"}])
    client = FakeClient({"/search": lambda p: {"tracks": {"items": [track(3)]}}})
    assert catalog.resolve(s.db, client, s, say=lambda *_: None) == (0, 1)
    assert s.db.execute("SELECT track_uri FROM songs").fetchone()[0] is None


class FakeWeb:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, path, **params):
        self.calls.append(path)
        answer = self.routes.get(path)
        return answer(params) if callable(answer) else answer


def test_link_reads_deezer_and_musicbrainz(tmp_path):
    s = store(tmp_path)
    s.db.execute("INSERT INTO songs (title, artist, isrc) VALUES ('Copper Tide', 'Juniper Echo', 'XXA112600007')")
    s.db.execute("INSERT INTO songs (title, artist) VALUES ('Paper Moon', 'Orchid Satellite')")
    deezer = FakeWeb({
        "/track/isrc:XXA112600007": {"id": 11, "bpm": 122.4, "gain": -8.1, "rank": 400000, "isrc": "XXA112600007"},
        "/search/track": {"data": [{"id": 12, "title": "Paper Moon", "artist": {"name": "Orchid Satellite"}}]},
        "/track/12": {"id": 12, "bpm": 0, "gain": -6.0, "rank": 9000, "isrc": "XXA112600012"},
    })
    mb = FakeWeb({
        "/isrc/XXA112600007": {"recordings": [{"id": "rec-7"}]},
        "/recording/rec-7": {"id": "rec-7", "artist-credit": [{"artist": {"id": "art-1"}}],
                             "tags": [{"name": "dance", "count": 1}], "genres": [{"name": "nu-disco", "count": 2}]},
        "/artist/art-1": {"genres": [{"name": "house", "count": 3}, {"name": "nu-disco", "count": 1}]},
        "/isrc/XXA112600012": {"recordings": []},
    })
    assert links.link(s.db, deezer, mb, say=lambda *_: None) == (2, 1, 2, 0)
    a, b = s.db.execute("SELECT * FROM songs ORDER BY id").fetchall()
    assert (a["deezer_id"], a["bpm"], a["mb_recording"]) == (11, 122.4, "rec-7")
    assert json.loads(a["tags"]) == ["nu-disco", "dance", "house"]
    assert (b["deezer_id"], b["bpm"], b["isrc"]) == (12, None, "XXA112600012")  # Deezer's 0 = unknown
    assert links.link(s.db, deezer, mb, say=lambda *_: None) == (0, 0, 0, 0)  # linked once


def test_deezer_not_found_is_an_error_object():
    assert links._ok({"error": {"type": "DataException", "code": 800}}) is None


def test_web_retries_429_then_reads_json():
    answers = [(429, b""), (200, b'{"ok": 1}')]
    sleeps = []
    web = Web("https://example.test", transport=lambda url, headers: answers.pop(0), sleep=sleeps.append,
              clock=lambda: 0.0, min_interval=0)
    assert web.get("/x", q="a b") == {"ok": 1}
    assert sleeps and web.requests == 2


def test_cli_lists_export_and_status(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("RECOMMENDER_NO_DRIVE", "1")
    monkeypatch.delenv("SPOTIFY_CLIENT_ID", raising=False)
    a = write_tsv(tmp_path / "Gym.tsv", [("Copper Tide", "Juniper Echo", ""), ("Paper Moon", "Orchid", "")])
    b = write_tsv(tmp_path / "Liked Songs.tsv", [("Copper Tide", "Juniper Echo", "")])
    db = str(tmp_path / "r.db")
    assert main(["taste", "lists", str(a), str(b), "--db", db]) == 0
    out = capsys.readouterr().out
    assert "2 songs" in out and "Gym (tsv): 2 songs; 1 also in Liked Songs" in out
    assert main(["taste", "export", "--tsv", str(tmp_path / "c.tsv"), "--db", db]) == 0
    lines = (tmp_path / "c.tsv").read_text().splitlines()
    assert lines[0].startswith("song_id\ttitle") and "Gym; Liked Songs" in lines[1]


def test_web_waits_retry_after_on_503():
    answers = [(503, b"", 7.0), (200, b"[]", None)]
    sleeps = []
    web = Web("https://example.test", transport=lambda url, headers: answers.pop(0), sleep=sleeps.append,
              clock=lambda: 0.0, min_interval=0)
    assert web.get("/x") == []
    assert sleeps == [7.0]


def test_a_failed_lookup_leaves_the_song_for_next_time(tmp_path):
    s = store(tmp_path)
    s.db.execute("INSERT INTO songs (title, artist, isrc) VALUES ('Copper Tide', 'Juniper Echo', 'XXA112600007')")

    class Down:
        def get(self, path, **params):
            raise links.WebError("gave up")

    deezer = FakeWeb({"/track/isrc:XXA112600007": {"id": 11, "bpm": 120}})
    assert links.link(s.db, deezer, Down(), say=lambda *_: None) == (0, 0, 1, 1)
    assert s.db.execute("SELECT linked_at FROM songs").fetchone()[0] is None


def test_lists_folder_is_read_by_build(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("RECOMMENDER_NO_DRIVE", "1")
    (tmp_path / "taste" / "lists").mkdir(parents=True)
    write_tsv(tmp_path / "taste" / "lists" / "KMT - Beast Mode.tsv", [("Copper Tide", "Juniper Echo", "")])
    assert main(["taste", "lists", "--db", str(tmp_path / "recommender.db")]) == 0
    assert "KMT - Beast Mode (tsv): 1 rows" in capsys.readouterr().out


class FakeAnalyser:
    def __init__(self):
        self.paths = []

    def analyse(self, path):
        import array
        self.paths.append(path)
        genres = array.array("f", [0.1, 0.7, 0.2])
        return {"seconds": 30.0, "bpm": 121.0, "bpm_confidence": 3.2, "musical_key": "A", "mode": "minor",
                "key_strength": 0.7, "loudness": -7.5, "moods": {"danceable": 0.91, "happy": 0.4},
                "genres": genres.tobytes(), "embedding": array.array("f", [0.0] * 4).tobytes()}


def test_features_analyse_previews_once_and_show_in_the_catalog(tmp_path):
    from recommender.taste import audio
    s = store(tmp_path)
    audio.ensure(s.db)
    s.db.execute("INSERT INTO songs (title, artist, deezer_id) VALUES ('Copper Tide', 'Juniper Echo', 11)")
    s.db.execute("INSERT INTO songs (title, artist, deezer_id) VALUES ('Paper Moon', 'Orchid', 12)")
    s.db.execute("INSERT INTO songs (title, artist) VALUES ('Not On Deezer', 'Nobody')")
    deezer = FakeWeb({"/track/11": {"id": 11, "preview": "https://cdn.example/11.mp3"}, "/track/12": {"id": 12, "preview": ""}})

    def fetch(url, folder):
        path = tmp_path / "p.mp3"
        path.write_bytes(b"mp3")
        return path

    analyser = FakeAnalyser()
    assert audio.analyse_songs(s.db, deezer, analyser, fetch=fetch, say=lambda *_: None) == (1, 1, 0)
    assert not (tmp_path / "p.mp3").exists()  # previews aren't kept
    assert audio.analyse_songs(s.db, deezer, analyser, fetch=fetch, say=lambda *_: None) == (0, 0, 0)
    rows = catalog.to_tsv(s.db, ["Rock---Indie", "Electronic---Nu-Disco", "Funk / Soul---Disco"]).splitlines()
    header, first = rows[0].split("\t"), rows[1].split("\t")
    row = dict(zip(header, first))
    assert (row["tempo"], row["key"], row["danceable"]) == ("121", "A minor", "0.91")
    assert row["top_genres"].startswith("Electronic---Nu-Disco 0.7, Funk / Soul---Disco 0.2")


def test_model_names_come_from_the_json():
    from recommender.taste.audio import _schema_names
    meta = {"schema": {"inputs": [{"name": "serving_default_model_Placeholder"}],
                       "outputs": [{"name": "PartitionedCall:0", "output_purpose": "predictions"},
                                   {"name": "PartitionedCall:1", "output_purpose": "embeddings"}]}}
    assert _schema_names(meta, "embeddings") == ("serving_default_model_Placeholder", "PartitionedCall:1")
    assert _schema_names(meta, "predictions")[1] == "PartitionedCall:0"


def test_model_download_retries_and_keeps_going(tmp_path):
    from recommender.taste import audio
    calls = []

    def fetch(url, part):
        calls.append(url)
        if len(calls) < 3:
            raise TimeoutError("The handshake operation timed out")
        part.write_bytes(b"model")

    pb, meta = audio.model_files(tmp_path, audio.EMBEDDING, fetch=fetch, sleep=lambda s: None)
    assert pb.read_bytes() == b"model" and meta.exists() and len(calls) == 4
    assert audio.model_files(tmp_path, audio.EMBEDDING, fetch=fetch, sleep=lambda s: None) == [pb, meta]


def test_model_download_gives_up_with_a_clear_error(tmp_path):
    import pytest
    from recommender.taste import audio

    def fetch(url, part):
        raise OSError("down")

    with pytest.raises(audio.ModelDownloadError):
        audio.model_files(tmp_path, audio.EMBEDDING, fetch=fetch, sleep=lambda s: None, tries=2)

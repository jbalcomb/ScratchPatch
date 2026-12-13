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


def test_pool_takes_artist_and_related_tracks_but_not_listed_songs(tmp_path):
    from recommender.taste import pool
    s = store(tmp_path)
    s.db.execute("INSERT INTO songs (title, artist, deezer_id, deezer_artist) VALUES ('Copper Tide', 'Juniper Echo', 11, 100)")
    catalog.add_list(s.db, "Lab", "tsv", [{"title": "Copper Tide", "artist": "Juniper Echo"}])
    t = lambda i, title, artist, aid: {"id": i, "title": title, "artist": {"id": aid, "name": artist}, "rank": 5}
    deezer = FakeWeb({
        "/artist/100/top": {"data": [t(11, "Copper Tide", "Juniper Echo", 100), t(21, "Brass Tide", "Juniper Echo", 100)]},
        "/artist/100/related": {"data": [{"id": 200}, {"id": 100}]},
        "/artist/200/top": {"data": [t(31, "Velvet Hour", "Orchid", 200), t(21, "Brass Tide", "Juniper Echo", 100)]},
    })
    added, before = pool.build(s.db, deezer, say=lambda *_: None)
    assert (added, before) == (2, 0)
    rows = {r["deezer_id"]: r["found_by"] for r in s.db.execute(
        "SELECT s.deezer_id, p.found_by FROM songs s JOIN song_pool p ON p.song_id = s.id")}
    assert rows == {21: "artist", 31: "related"}
    assert "1 songs; " in catalog.summary(s.db)  # the pool isn't counted as list songs
    assert pool.build(s.db, deezer, say=lambda *_: None) == (0, 2)


def _synthetic(s, rng, n_list=60, n_pool=240):
    """List songs are danceable, fast and 'Nu-Disco'; pool songs aren't, on average."""
    import numpy as np
    from recommender.taste import audio, pool
    audio.ensure(s.db)
    pool.ensure(s.db)
    for i in range(n_list + n_pool):
        chosen = i < n_list
        origin = "list" if chosen else "pool"
        sid = s.db.execute("INSERT INTO songs (title, artist, deezer_id, deezer_artist, origin) VALUES (?, ?, ?, ?, ?)",
                           (f"Song {i}", f"Artist {i % 40}", 1000 + i, i % 40, origin)).lastrowid
        if chosen:
            s.db.execute("INSERT INTO song_lists VALUES (?, ?, ?, 'tsv')", ("Poolside Disco", sid, i))
            if i < 10:
                s.db.execute("INSERT INTO song_lists VALUES (?, ?, ?, 'tsv')", ("Liked Songs", sid, i))
        else:
            s.db.execute("INSERT INTO song_pool VALUES (?, ?, ?, '')", (sid, "related" if i % 2 else "artist", 1))
        dance = rng.normal(0.8 if chosen else 0.4, 0.15)
        genres = rng.random(3).astype(np.float32) * 0.2
        genres[1] += 0.6 if chosen else 0.0
        emb = rng.normal(0, 1, 8).astype(np.float32) + (np.float32(2) if chosen else np.float32(0))
        s.db.execute("""INSERT INTO song_audio (song_id, bpm, mode, loudness, moods, genres, embedding)
                        VALUES (?, ?, 'minor', -8, ?, ?, ?)""",
                     (sid, 124.0 if chosen else 100.0, json.dumps({"danceable": float(dance)}),
                      genres.tobytes(), emb.tobytes()))
    s.db.commit()


def test_train_learns_what_sets_a_context_apart(tmp_path):
    import pytest
    np = pytest.importorskip("numpy")
    from recommender.taste import model
    s = store(tmp_path)
    _synthetic(s, np.random.default_rng(3))
    contexts = {"workout": model.CONTEXTS["workout"]}
    data, trained = model.train(s.db, ["Rock---Indie", "Electronic---Nu-Disco", "Jazz---Bop"], contexts)
    c = trained["workout"]
    assert max(c.cv.values()) > 0.9
    weights = dict(zip(data.names, c.b))
    assert weights["style: Nu-Disco (Electronic)"] > 0 and weights["mood: danceable"] > 0
    assert weights["style: Nu-Disco (Electronic)"] > weights["style: Bop (Jazz)"]
    picked = model.recommend(data, c, n=5)
    assert len(picked) == 5 and all(data.origin[i] == "pool" for i in picked)
    tsv = model.recs_tsv(data, c, picked)
    assert tsv.splitlines()[0].startswith("rank\ttitle") and "deezer.com/track/" in tsv
    assert c.weights_tsv().splitlines()[1].split("\t")[0] in data.names
    assert len(model.recommend(data, c, n=50, only_related=True)) <= 120


def test_liked_songs_weigh_more_in_a_context():
    import pytest
    np = pytest.importorskip("numpy")
    from recommender.taste import model

    class D:
        ids = np.arange(4)
        origin = np.array(["list", "list", "list", "pool"])
        lists = [{"Poolside Disco", "Liked Songs"}, {"Poolside Disco"}, {"Liked Songs"}, set()]

    y, w = model.labels_for(D, model.CONTEXTS["workout"])
    assert list(y) == [1, 1, 0, 0]
    assert w[0] == 3 * w[1] and w[2] > 0 and w[3] == 4.0  # pool weighs as much as the chosen songs


def test_auc_basics():
    import pytest
    np = pytest.importorskip("numpy")
    from recommender.taste import model
    y = np.array([1, 1, 0, 0])
    w = np.ones(4)
    assert model.auc(np.array([3.0, 2, 1, 0]), y, w) == 1.0
    assert model.auc(np.array([0.0, 1, 2, 3]), y, w) == 0.0
    assert model.auc(np.array([1.0, 1, 1, 1]), y, w) == 0.5


def test_a_cut_preview_download_skips_the_song_and_carries_on(tmp_path):
    import http.client
    from recommender.taste import audio
    s = store(tmp_path)
    audio.ensure(s.db)
    s.db.execute("INSERT INTO songs (title, artist, deezer_id) VALUES ('Copper Tide', 'Juniper Echo', 11)")
    s.db.execute("INSERT INTO songs (title, artist, deezer_id) VALUES ('Paper Moon', 'Orchid', 12)")
    deezer = FakeWeb({"/track/11": {"preview": "https://cdn.example/11.mp3"}, "/track/12": {"preview": "https://cdn.example/12.mp3"}})

    def fetch(url, folder):
        if "11" in url:
            raise http.client.IncompleteRead(b"x" * 10, 100)
        path = tmp_path / "p.mp3"
        path.write_bytes(b"mp3")
        return path

    assert audio.analyse_songs(s.db, deezer, FakeAnalyser(), fetch=fetch, say=lambda *_: None) == (1, 0, 1)


def test_model_download_retries_a_cut_file(tmp_path):
    import http.client
    from recommender.taste import audio
    calls = []

    def fetch(url, part):
        calls.append(url)
        if len(calls) == 1:
            raise http.client.IncompleteRead(b"x", 10)
        part.write_bytes(b"model")

    assert audio.model_files(tmp_path, audio.EMBEDDING, fetch=fetch, sleep=lambda s: None)[0].read_bytes() == b"model"

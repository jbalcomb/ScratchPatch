import json
import shutil
import sqlite3

import pytest

from fakes import FakeClient, track
from recommender.screens import layout, parsers, pipeline, resolve, store
from recommender.screens.ocr import Line, parse_tsv
from recommender.screens.parsers import Item
from recommender.screens.stitch import Stitcher
from recommender.spotify.store import Store


def line(text, top, left=220, height=34, conf=95):
    return Line(text, left, top, left + 20 * len(text), top + height, conf)


def spotify_screen(rows, start=40, pitch=176, art=True):
    """Lines as tesseract would give them for a Spotify list: title, artist, per row."""
    lines = []
    for n, (title, artist) in enumerate(rows):
        top = start + n * pitch
        if art:
            lines.append(line("~=", top + 10, left=50, conf=40))  # noise read off the album art
        lines.append(line(title, top))
        lines.append(line(artist, top + 65, height=30))
    return lines


def test_parse_tsv_groups_words_into_lines():
    header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext"
    rows = [header,
            "5\t1\t1\t1\t1\t1\t220\t18\t100\t33\t96.1\tStatic",
            "5\t1\t1\t1\t1\t2\t330\t19\t110\t32\t95.9\tComet",
            "4\t1\t1\t1\t2\t0\t224\t83\t300\t34\t-1\t",
            "5\t1\t1\t1\t2\t1\t224\t83\t300\t34\t94.0\tHarbor"]
    lines = parse_tsv("\n".join(rows))
    assert [l.text for l in lines] == ["Static Comet", "Harbor"]
    assert (lines[0].left, lines[0].right, lines[0].top) == (220, 440, 18)
    assert lines[0].conf == pytest.approx(96.0)


def test_blocks_pair_title_and_artist_and_drop_cut_rows():
    rows = [(f"Song {n}", f"Artist {n}") for n in range(6)]
    lines = spotify_screen(rows, start=-60)            # first row's title is above the crop
    lines = [l for l in lines if l.top >= 0]
    blocks = layout.blocks(lines, 1080, 920)  # last row's artist line ends 5 px above the bottom
    assert [[l.text for l in b] for b in blocks] == [[f"Song {n}", f"Artist {n}"] for n in range(1, 5)]


def test_blocks_keep_explicit_badge_lines_in_the_column():
    lines = [line("Willow Atlas", 40), line("Prairie Quiet", 105, left=272, height=30),
             line("Harvest Atlas", 216), line("Midnight Static", 281, height=30),
             line("Tidal Prairie", 392), line("Orchid Satellite", 457, height=30)]
    blocks = layout.blocks(lines, 1080, 1000)
    assert [b[1].text for b in blocks] == ["Prairie Quiet", "Midnight Static", "Orchid Satellite"]


def test_spotify_parser_strips_badges_and_splits_artists():
    blocks = [[line("Lantern River", 0), line("E Harbor Signal, Paper Trio", 65)],
              [line("Shuffle", 200), line("Add", 265)],
              [line("lvory Cobalt", 400), line("Granite Falcons", 465)],
              [line("Take a Walk", 600), line("DB) Video « Passion Pit", 665)],
              [line("Little Secrets", 800), line("Video « Passion Pit", 865)]]
    items = parsers.spotify(blocks)
    assert [(i.title, i.subtitle) for i in items] == [("Lantern River", "Harbor Signal, Paper Trio"),
                                                      ("Ivory Cobalt", "Granite Falcons"),
                                                      ("Take a Walk", "Passion Pit"),
                                                      ("Little Secrets", "Passion Pit")]
    assert items[0].fields == {"artists": ["Harbor Signal", "Paper Trio"], "explicit_badge": True, "video": False}
    assert items[2].fields["video"] and not items[2].fields["explicit_badge"]


def test_youtube_parser_takes_two_line_titles_and_channel():
    blocks = [[line("How to build a home lab on a budget", 0), line("part two", 40),
               line("Some Channel · 1.2M views · 3 years ago", 90)]]
    [item] = parsers.youtube(blocks)
    assert item.title == "How to build a home lab on a budget part two"
    assert item.subtitle == "Some Channel"


def items(*names, conf=90):
    return [Item(n, f"by {n}", conf=conf) for n in names]


def test_stitcher_joins_overlapping_frames():
    s = Stitcher()
    s.add_frame(items("a1", "b2", "c3", "d4"), 0)
    s.add_frame(items("c3", "d4", "e5", "f6"), 1)
    s.add_frame(items("f6", "g7"), 2)
    assert [i.title for i, _ in s.result()] == ["a1", "b2", "c3", "d4", "e5", "f6", "g7"]
    assert not s.gaps


def test_stitcher_outvotes_a_bad_reading_and_handles_a_missed_row():
    s = Stitcher()
    s.add_frame(items("Ivory Cobalt", "Willow Atlas", "Harvest Moon"), 0)
    s.add_frame(items("Ivory Coba1t", "Harvest Moon", "Tidal Prairie") , 1)   # missed Willow Atlas
    s.add_frame(items("Ivory Cobalt", "Willow Atlas", "Harvest Moon", "Tidal Prairie"), 2)
    result = s.result()
    assert [i.title for i, _ in result] == ["Ivory Cobalt", "Willow Atlas", "Harvest Moon", "Tidal Prairie"]
    assert len(result[0][1].frames) == 3


def test_stitcher_records_a_gap_when_nothing_overlaps():
    s = Stitcher()
    s.add_frame(items("a1 alpha", "b2 beta"), 0)
    s.add_frame(items("x9 xray", "y8 yankee"), 1)
    assert [i.title for i, _ in s.result()] == ["a1 alpha", "b2 beta", "x9 xray", "y8 yankee"]
    assert s.gaps == [1]


class FakeFrame:
    def __init__(self, index, lines):
        self.index, self.time, self.width, self.height, self.lines = index, index / 3, 1080, 1200, lines


def fake_video(screens):
    def frame_source(path, fps, crop):
        return (FakeFrame(n, lines) for n, lines in enumerate(screens))
    return frame_source


def test_pipeline_reads_store_and_stops_at_recommended(tmp_path):
    songs = [(f"Song Title {n}", f"Artist Name {n}") for n in range(12)]
    screens = [spotify_screen(songs[0:6]), spotify_screen(songs[3:9]), spotify_screen(songs[6:12]),
               spotify_screen(songs[9:12]) + [line("Recommended", 700, left=44)]
               + spotify_screen([("Not Mine", "Someone")], start=800),
               spotify_screen([("Later Frame", "Ignored")])]
    video = tmp_path / "Road_Trip.mp4"
    video.write_bytes(b"not really a video")
    db = Store(tmp_path / "r.db").db
    capture_id, rows, stats = pipeline.import_video(db, video, "spotify", frame_source=fake_video(screens),
                                                    read_lines=lambda frame: frame.lines)
    # Rows at a frame's top and bottom edges are dropped, so each fake screen gives its middle rows;
    # the overlap is enough to rebuild the list.
    titles = [r["title"] for r in store.items(db, capture_id)]
    assert "Not Mine" not in titles and "Later Frame" not in titles
    assert titles == [t for t, _ in songs][:len(titles)]
    assert stats["stopped_at"] is not None
    assert db.execute("SELECT list_name FROM screen_captures").fetchone()[0] == "Road Trip"
    # Same file again: skipped.
    assert pipeline.import_video(db, video, "spotify", frame_source=fake_video(screens),
                                 read_lines=lambda frame: frame.lines) is None
    tsv_text = pipeline.to_tsv(db, capture_id)
    assert tsv_text.splitlines()[0].startswith("position\ttitle\tsubtitle\ttrack_uri")


def test_resolve_matches_through_search(tmp_path):
    spotify_store = Store(tmp_path / "r.db")
    db = spotify_store.db
    store.ensure(db)
    capture_id = store.save(db, {"service": "spotify", "list_name": "x"}, [])
    db.execute("INSERT INTO screen_items (capture_id, position, title, subtitle, fields) VALUES (?, 1, ?, ?, ?)",
               (capture_id, "Song 1", "Artist 1", json.dumps({"artists": ["Artist 1"]})))
    db.execute("INSERT INTO screen_items (capture_id, position, title, subtitle, fields) VALUES (?, 2, ?, ?, ?)",
               (capture_id, "Nothing Like It", "Nobody", json.dumps({"artists": ["Nobody"]})))
    wrong = track(9)
    client = FakeClient({"/search": lambda params: {"tracks": {"items": [wrong, track(1)]}}})
    matched, unmatched = resolve.resolve_capture(client, spotify_store, capture_id)
    assert (matched, unmatched) == (1, 1)
    uri = db.execute("SELECT track_uri FROM screen_items WHERE position = 1").fetchone()[0]
    assert uri == "spotify:track:t1"
    assert db.execute("SELECT album_name FROM tracks WHERE uri = ?", (uri,)).fetchone()[0] == "Album 1"


def test_resolve_accepts_titles_cut_short():
    assert resolve.score("Lantern Driftwood Ec…", ["Falcon Velvet"],
                         {"name": "Lantern Driftwood Echo", "artists": [{"name": "Falcon Velvet"}]}) > 0.95


needs_tools = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("tesseract")),
                                 reason="needs ffmpeg and tesseract")


@needs_tools
def test_end_to_end_on_a_made_up_recording(tmp_path):
    pytest.importorskip("PIL")
    import screenfakes
    songs = screenfakes.tracks(30, seed=5)
    video = screenfakes.make_video(tmp_path / "mix.mp4", songs, screenfakes.tracks(3, seed=99), speed=1200, seed=5)
    rows, stats = pipeline.read_video(video, "spotify")
    got = [(i.title, i.subtitle) for i, _ in rows]
    want = [(s["title"], ", ".join(s["artists"])) for s in songs]
    assert len(got) == len(want)
    assert sum(g == w for g, w in zip(got, want)) >= 28
    assert stats["stopped_at"] is not None


def test_row_gap_ignores_touching_lines():
    # Pairs 34 px tall with a 30 px gap inside a row and ~110 px between rows; one pair touches.
    lines = []
    for n, inner in enumerate([30, 30, -1, 30, 30]):
        top = n * 176
        lines += [line(f"T{n}", top), line(f"A{n}", top + 34 + inner)]
    split = layout.row_gap(lines, 34)
    assert 30 < split < 100


def test_stitcher_keeps_songs_a_playlist_repeats():
    s = Stitcher()
    s.add_frame(items("d1", "a1", "b2", "c3"), 0)
    s.add_frame(items("b2", "c3", "e5", "f6"), 1)
    s.add_frame(items("e5", "f6", "a1", "b2"), 2)
    s.add_frame(items("a1", "b2", "c3", "g7"), 3)   # the repeat: longest run is the first copy
    assert [i.title for i, _ in s.result()] == ["d1", "a1", "b2", "c3", "e5", "f6", "a1", "b2", "c3", "g7"]


def test_stitcher_inserts_a_row_earlier_frames_missed_above_the_anchor():
    s = Stitcher()
    s.add_frame(items("a1 Amber", "b2 Beta", "d4 Delta"), 0)          # c3 missed
    s.add_frame(items("b2 Beta", "c3 Charlie", "d4 Delta", "e5 Echo"), 1)
    assert [i.title for i, _ in s.result()] == ["a1 Amber", "b2 Beta", "c3 Charlie", "d4 Delta", "e5 Echo"]


def test_drop_swapped_rows():
    s = Stitcher()
    s.add_frame([Item("Song A", "The Band"), Item("Song B", "The Band"), Item("The Band", "eee")], 0)
    s.add_frame([Item("Song A", "The Band"), Item("Song B", "The Band")], 1)
    assert [i.title for i, _ in pipeline.drop_swapped(s.result())] == ["Song A", "Song B"]


def test_drop_echoes_of_a_frame_that_did_not_line_up():
    s = Stitcher()
    s.add_frame([Item("Song A", "X"), Item("Song B", "Y")], 0)
    s.add_frame([Item("Song C", "Z"), Item("Song D", "W")], 1)           # no overlap: appended
    s.add_frame([Item("Song B", "Y"), Item("Song C", "Z"), Item("Song D", "W"), Item("Song E", "V")], 2)
    s.add_frame([Item("Song C", "Z"), Item("Sorg D", "W"), Item("Song E", "V")], 3)
    rows = pipeline.drop_echoes(s.result())
    titles = [i.title for i, _ in rows]
    assert titles.count("Song C") == 1 and "Song E" in titles

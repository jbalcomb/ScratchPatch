"""screens compress-test: smaller copies of a recording, read and compared with the original's list."""

import shutil

import pytest

from recommender.screens import compress
from recommender.screens.compress import Variant, compare
from recommender.screens.parsers import Item
from recommender.screens.stitch import Stitcher


def rows(*pairs):
    stitcher = Stitcher()
    stitcher.add_frame([Item(t, s, conf=95) for t, s in pairs], 0)
    return stitcher.result()


SONGS = [("Amber Neon", "Velvet Harbor"), ("Static Comet", "Golden River"), ("Paper Echo", "Lantern Band"),
         ("Silver Hollow", "Signal Trio")]


def test_variant_spec_and_filters():
    v = Variant.parse("h265:28:12:1080")
    assert v == Variant("h265", 28, 12.0, 1080)
    assert v.filters() == "fps=12,scale=1080:-2,format=gray,format=yuv420p"
    assert Variant.parse("av1:45:0:0").filters() == "format=gray,format=yuv420p"  # all frames, full width
    for bad in ("h266:28:12:1080", "h265:28:12", "h265:x:12:1080"):
        with pytest.raises(ValueError):
            Variant.parse(bad)


def test_compare_counts_same_changed_missing_extra():
    reference = rows(*SONGS)
    assert compare(reference, rows(*SONGS))["identical"]
    assert compare(reference, rows(("amber  neon!", "Velvet Harbor"), *SONGS[1:]))["identical"]  # same once normalised
    misread = compare(reference, rows(SONGS[0], ("Statlc Comet", "Golden River"), *SONGS[2:]))
    assert (misread["same"], misread["changed"], misread["identical"]) == (3, 1, False)
    assert "Static Comet" in misread["examples"][0] and "Statlc Comet" in misread["examples"][0]
    gone = compare(reference, rows(SONGS[0], *SONGS[2:]))
    assert (gone["missing"], gone["extra"]) == (1, 0)
    assert gone["examples"] == ["missing: Static Comet — Golden River"]
    more = compare(reference, rows(*SONGS, ("Copper Morning", "Glass")))
    assert (more["extra"], more["same"]) == (1, 4)


def fake_result(variant, size, identical):
    return {"variant": variant, "size": size, "rows": 4, "conf": 95.0, "frames_read": 10, "gaps": 0, "seconds": 1,
            "same": 4 if identical else 3, "changed": 0 if identical else 1, "missing": 0, "extra": 0,
            "examples": [], "identical": identical}


def test_report_picks_the_smallest_that_is_the_same_everywhere():
    small, medium, large = Variant("av1", 55, 12, 1080), Variant("h265", 36, 12, 1080), Variant("h265", 28, 12, 1080)
    original = {"size": 100_000_000, "duration": 60, "rows": 4, "conf": 95.0, "frames_read": 10, "gaps": 0,
                "seconds": 1}
    tests = [{"video": f"{n}.mp4", "original": original, "frames": {"size": 50_000_000, "count": 300},
              "variants": [fake_result(small, 2_000_000, n == "a"),  # misreads the second recording
                           fake_result(medium, 5_000_000, True), fake_result(large, 9_000_000, True)]}
             for n in ("a", "b")]
    text = "\n".join(compress.report(tests, [small, medium, large]))
    assert "Smallest that reads the same in every recording: h265 crf 36, 12 fps, 1080 wide (5.0%" in text
    assert "One step bigger, for a margin: h265 crf 28, 12 fps, 1080 wide (9.0%" in text
    assert "av1 crf 55, 12 fps, 1080 wide" in text and "1/2" in text


needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


@needs_ffmpeg
def test_whole_run_with_a_stand_in_reader(tmp_path, capsys):
    """Real ffmpeg copies, a stand-in for OCR: the 480-wide copy 'misreads' a row."""
    pytest.importorskip("PIL")
    import screenfakes
    folder = tmp_path / "videos"
    folder.mkdir()
    screenfakes.make_video(folder / "Mix.mp4", screenfakes.tracks(6), speed=1500, seed=2)

    def read(path, service, **options):
        assert service == "spotify"
        width, _, _ = compress.frames_mod.probe(path)
        stats = {"frames_read": 5, "warnings": []}
        return (rows(SONGS[0], ("Statlc Comet", "Golden River"), *SONGS[2:]) if width == 480 else rows(*SONGS)), stats

    variants = [Variant("h264", 30, 12, 1080), Variant("h264", 30, 12, 480)]
    original_read = compress.pipeline.read_video
    compress.pipeline.read_video = read
    try:
        assert compress.run(folder, "spotify", variants=variants, keep=tmp_path / "keep",
                            csv_path=tmp_path / "out.csv") == 0
    finally:
        compress.pipeline.read_video = original_read
    out = capsys.readouterr().out
    assert "Smallest that reads the same in every recording: h264 crf 30, 12 fps, 1080 wide" in out
    assert "Statlc Comet" in out  # the misread row is shown
    kept = sorted(p.name for p in (tmp_path / "keep").iterdir())
    assert len([k for k in kept if k.endswith(".mp4")]) == 2 and "Mix - frames" in kept
    assert list((tmp_path / "keep" / "Mix - frames").glob("*.png"))
    csv_text = (tmp_path / "out.csv").read_text()
    assert csv_text.count("Mix.mp4") == 4  # original, two copies, frames


@needs_ffmpeg
def test_copies_are_gray_silent_and_resized(tmp_path):
    pytest.importorskip("PIL")
    import screenfakes
    video = screenfakes.make_video(tmp_path / "Mix.mp4", screenfakes.tracks(4), speed=1500, seed=2)
    copy = compress.encode(video, tmp_path / "copy.mp4", Variant("h264", 30, 6, 720), compress.available_encoders())
    width, height, _ = compress.frames_mod.probe(copy)
    assert width == 720 and height == 1600
    import subprocess
    streams = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,r_frame_rate",
                              "-of", "csv=p=0", str(copy)], capture_output=True, text=True, check=True).stdout.split()
    assert streams == ["video,6/1"]  # no sound, 6 frames a second

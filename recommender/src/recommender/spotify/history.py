"""Import Spotify's privacy data exports into `plays` (source 'export').

Two kinds of export, both requested at spotify.com/account/privacy:

  * Extended streaming history (the one we want; Spotify says it can take up to 30 days):
    Streaming_History_Audio_*.json with per-play fields such as ts, platform, ms_played,
    spotify_track_uri, reason_start, reason_end, shuffle, skipped, offline. The whole
    lifetime of the account. Podcast plays (spotify_episode_uri) are kept as well.
  * Account data (faster, about 5 days): StreamingHistory_music_*.json with only endTime,
    artistName, trackName and msPlayed, for the last year. No URIs, so imported with
    track_uri NULL. Useful until the extended one arrives.

Give it the unzipped folder or the .zip itself. Re-importing the same files adds nothing.
"""

import json
import logging
import zipfile
from pathlib import Path, PurePosixPath

log = logging.getLogger(__name__)


def import_history(store, path):
    """Returns (files read, plays added)."""
    files = added = 0
    for name, data in _json_files(Path(path)):
        stem = PurePosixPath(name).name
        if stem.startswith("Streaming_History_Audio") or stem.startswith("endsong"):
            rows, kind = data, "extended"
        elif stem.startswith("StreamingHistory_music") or stem.startswith("StreamingHistory"):
            rows, kind = data, "account"
        else:
            continue
        if not isinstance(rows, list):
            log.warning("%s: not a list of plays, skipped", name)
            continue
        files += 1
        file_added = sum(_add(store, row, kind) for row in rows)
        added += file_added
        log.info("%s: %d plays, %d new", name, len(rows), file_added)
        store.commit()
    return files, added


def _add(store, row, kind):
    if kind == "extended":
        uri = row.get("spotify_track_uri") or row.get("spotify_episode_uri")
        return store.add_play(
            "export", row["ts"], uri,
            track_name=row.get("master_metadata_track_name") or row.get("episode_name"),
            artist_name=row.get("master_metadata_album_artist_name") or row.get("episode_show_name"),
            album_name=row.get("master_metadata_album_album_name"),
            ms_played=row.get("ms_played"), platform=row.get("platform"),
            reason_start=row.get("reason_start"), reason_end=row.get("reason_end"),
            skipped=_flag(row.get("skipped")), shuffle=_flag(row.get("shuffle")),
            offline=_flag(row.get("offline")), raw=row)
    # Account data: "endTime": "2026-03-01 18:22" (UTC, minute precision)
    return store.add_play(
        "export", row["endTime"].replace(" ", "T") + ":00Z", None,
        track_name=row.get("trackName"), artist_name=row.get("artistName"),
        ms_played=row.get("msPlayed"), raw=row)


def _flag(value):
    return None if value is None else int(bool(value))


def _json_files(path):
    if path.is_file() and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            for name in sorted(archive.namelist()):
                if name.endswith(".json") and not name.startswith("__MACOSX"):
                    yield name, json.loads(archive.read(name))
    elif path.is_dir():
        for file in sorted(path.rglob("*.json")):
            yield str(file), json.loads(file.read_text(encoding="utf-8"))
    elif path.suffix == ".json":
        yield str(path), json.loads(path.read_text(encoding="utf-8"))
    else:
        raise FileNotFoundError(f"{path}: expected the export folder, its .zip, or a .json file")

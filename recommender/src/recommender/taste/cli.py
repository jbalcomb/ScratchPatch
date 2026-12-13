"""`python -m recommender taste <command>`: the song catalog (step 3, part 1).

  build [TSV ...]   everything below in order: lists, resolve (if signed in to Spotify), link, export.
                    Writes $RECOMMENDER_HOME/taste/catalog.tsv and, if `drive login` was done, a copy
                    to Google Drive under Recommender/taste.
  lists [TSV ...]   load every list into the catalog: Liked Songs and your own playlists from the API,
                    lists read from screen recordings, every TSV in $RECOMMENDER_HOME/taste/lists/, and
                    these TSV files (each list is named by its file name)
  resolve           find each song's Spotify track and ISRC (search; needs the Spotify sign-in)
  link              find each song on Deezer (BPM, loudness, preview) and MusicBrainz (tags, genres)
  features          what each song sounds like, from its Deezer preview: tempo, key, loudness, moods,
                    Discogs styles, embedding (audio.py). Runs in the recommender-audio container.
                    --limit N to try a few first
  status            how many songs, how many identified and linked, and how the lists overlap
  export            the catalog as TSV (--tsv FILE, default: to the screen)

  --again           resolve/link: redo songs done before
"""

import logging
import os
import sys
from pathlib import Path

from ..spotify.auth import SignInError
from . import catalog, links, web


def add_parser(sub):
    taste = sub.add_parser("taste", help="song catalog and taste model (step 3)")
    taste.add_argument("command", choices=["build", "lists", "resolve", "link", "features", "status", "export"])
    taste.add_argument("--limit", type=int, help="features: only this many songs")
    taste.add_argument("files", nargs="*", help="build/lists: list TSV files")
    taste.add_argument("--tsv", help="export: write here instead of to the screen")
    taste.add_argument("--again", action="store_true", help="resolve/link: redo songs done before")
    return taste


def run(args, spotify_store, make_client):
    db = spotify_store.db
    catalog.ensure(db)
    command = args.command
    if command in ("build", "lists"):
        folder = spotify_store.path.parent / "taste" / "lists"
        args.files = sorted(set(map(str, folder.glob("*.tsv")))) + list(args.files) if folder.is_dir() else list(args.files)
        missing = [f for f in args.files if not Path(f).is_file()]
        if missing:
            print(f"not found: {', '.join(missing)}", file=sys.stderr)
            return 2
        for name, source, count, new in catalog.build_lists(db, args.files):
            print(f"{name} ({source}): {count} rows, {new} new songs")
    if command in ("build", "resolve"):
        try:
            client = make_client()
        except SignInError as error:  # not signed in: build carries on without Spotify
            if command == "resolve":
                raise
            print(f"Spotify: skipped, songs are matched on Deezer by title and artist instead ({error})")
        else:
            matched, unmatched = catalog.resolve(db, client, spotify_store, again=args.again)
            print(f"Spotify: {matched} songs identified, {unmatched} not found")
    if command in ("build", "link"):
        on_deezer, on_mb, looked, failed = links.link(db, web.deezer(), web.musicbrainz(), again=args.again)
        print(f"Looked up {looked} songs: {on_deezer} on Deezer, {on_mb} on MusicBrainz"
              + (f"; {failed} failed (run link again later)" if failed else ""))
    models = spotify_store.path.parent / "models"
    if command == "features":
        from . import audio
        try:
            analyser = audio.Analyser(models)
        except ImportError:
            print("Essentia isn't installed here: run this in the recommender-audio container.", file=sys.stderr)
            return 2
        except audio.ModelDownloadError as error:
            print(f"{error}\nThe models site may be down for a while; run features again later "
                  "(files already downloaded are kept).", file=sys.stderr)
            return 1
        done, no_preview, failed = audio.analyse_songs(db, web.deezer(), analyser, again=args.again, limit=args.limit)
        print(f"Analysed {done} songs; {no_preview} have no Deezer preview"
              + (f"; {failed} failed (run features again later)" if failed else ""))
        audio_done = db.execute("SELECT COUNT(*) FROM song_audio WHERE error IS NULL").fetchone()[0]
        print(f"{audio_done} of {db.execute('SELECT COUNT(*) FROM songs').fetchone()[0]} songs have audio features")
    from .audio import genre_labels
    labels = genre_labels(models)
    if command == "export" and not args.tsv:
        sys.stdout.write(catalog.to_tsv(db, labels))
        return 0
    if command in ("build", "export", "features"):
        path = Path(args.tsv) if args.tsv else spotify_store.path.parent / "taste" / "catalog.tsv"
        path.parent.mkdir(parents=True, exist_ok=True)
        text = catalog.to_tsv(db, labels)
        path.write_text(text, encoding="utf-8")
        print(f"Wrote {path}")
        _to_drive(text)
    if command in ("build", "lists", "status"):
        print(catalog.summary(db))
    return 0


def _to_drive(text):
    from .. import gdrive
    if os.environ.get("RECOMMENDER_NO_DRIVE"):
        return
    try:
        drive = gdrive.from_env()
        if drive is None:
            return
        drive.folder_path = ["Recommender", "taste"]
        print(f"Google Drive copy: {drive.put_tsv('catalog.tsv', text)}")
    except gdrive.DriveError as error:
        logging.getLogger(__name__).warning("Google Drive copy failed: %s", error)

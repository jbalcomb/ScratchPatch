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
  pool              the background pool: top tracks of your listed artists and of their related artists,
                    from Deezer (pool.py); then run features again so they're analysed too
  train             learn the per-context weights and score the pool (model.py; recommender-audio
                    container). Writes to $RECOMMENDER_HOME/taste/: report.tsv (held-out accuracy),
                    weights-<context>.tsv, and the first picks: workout-picks.tsv, lab-picks.tsv,
                    discovery.tsv. Contexts: model.CONTEXTS, or taste/contexts.json if present.
  status            how many songs, how many identified and linked, and how the lists overlap
  export            the catalog as TSV (--tsv FILE, default: to the screen)

  --again           resolve/link: redo songs done before
"""

import logging
import os
import re
import sys
from pathlib import Path

from ..spotify.auth import SignInError
from . import catalog, links, web


def add_parser(sub):
    taste = sub.add_parser("taste", help="song catalog and taste model (step 3)")
    taste.add_argument("command", choices=["build", "lists", "resolve", "link", "features", "pool", "train", "status",
                                                "export"])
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
            print(error, file=sys.stderr)
            if error.retryable:
                print("The models site may be down for a while; run features again later "
                      "(files already downloaded are kept).", file=sys.stderr)
            return 1
        done, no_preview, failed = audio.analyse_songs(db, web.deezer(), analyser, again=args.again, limit=args.limit)
        print(f"Analysed {done} songs; {no_preview} have no usable Deezer preview"
              + (f"; {failed} failed (run features again later)" if failed else ""))
        audio_done = db.execute("SELECT COUNT(*) FROM song_audio a JOIN songs s ON s.id = a.song_id "
                                "WHERE a.error IS NULL").fetchone()[0]
        print(f"{audio_done} of {db.execute('SELECT COUNT(*) FROM songs').fetchone()[0]} songs (lists and pool) "
              "have audio features")
    from .audio import genre_labels
    labels = genre_labels(models)
    if command == "pool":
        from . import pool
        added, before = pool.build(db, web.deezer())
        print(f"Pool: {added} songs added ({before} were there). Next: taste features, then taste train.")
        print(catalog.summary(db))
        return 0
    if command == "train":
        return _train(db, spotify_store.path.parent / "taste", labels)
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


PICKS = [("workout-picks.tsv", "workout", False), ("lab-picks.tsv", "lab", False)]
DISCOVERY = 30  # picks, shared across the Liked Songs buckets


def _slug(name):
    """'discovery: calm Funk / Soul' -> 'discovery-calm-funk-soul' (safe on Windows, Drive and in shells)."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "context"


def _train(db, folder, labels):
    try:
        from . import model
    except ImportError:
        print("numpy isn't installed here: run this in the recommender-audio container.", file=sys.stderr)
        return 2
    try:
        data, trained = model.train(db, labels, model.load_contexts(folder / "contexts.json"))
    except ValueError as error:
        print(error, file=sys.stderr)
        return 1
    folder.mkdir(parents=True, exist_ok=True)
    files = {"report.tsv": model.report_tsv(trained)}
    for name, c in trained.items():
        files[f"weights-{_slug(name)}.tsv"] = c.weights_tsv()
        s = c.summary()
        likes = [f"{n}" for n, b in sorted(zip(data.names, c.b), key=lambda t: -t[1])[:5] if b > 0]
        print(f"{name}: {s['chosen']} chosen vs {s['not_chosen']}; held-out AUC {c.cv[f'blend {c.blend:g}']:.2f} "
              f"(0.5 = guessing; regression share {c.blend:g}). Likes: {', '.join(likes) or 'nothing stands out'}")
    taken, songs = set(), set()
    for filename, ctx, related in PICKS:
        if ctx not in trained:
            continue
        picked = model.recommend(data, trained[ctx], exclude=taken, only_related=related,
                                 skip_songs=songs)
        taken |= {data.rows[i]["id"] for i in picked}
        files[filename] = model.recs_tsv(data, trained[ctx], picked)
    # Discovery: new artists only, shared across the Liked Songs buckets by size, best first within each. A bucket
    # too small to learn on its own uses the whole-list model ("general"), still picking only from its bucket.
    groups = []
    for bucket, n in model.split_picks(data.bucket_counts, DISCOVERY).items():
        c = trained.get(f"discovery: {bucket}")
        label = bucket
        if c is None:
            c, label = trained.get("general"), f"{bucket} (general model)"
        if c is None:
            continue
        picked = model.recommend(data, c, n=n, exclude=taken, only_related=True, skip_songs=songs, bucket=bucket)
        taken |= {data.rows[i]["id"] for i in picked}
        groups.append([label, c, picked, bucket])
    for group in sorted(groups, key=lambda g: -data.bucket_counts[g[3]]):  # a bucket that ran short: the
        short = DISCOVERY - sum(len(g[2]) for g in groups)                  # largest ones fill the gap
        if short <= 0:
            break
        more = model.recommend(data, group[1], n=short, exclude=taken, only_related=True, skip_songs=songs,
                               bucket=group[3])
        taken |= {data.rows[i]["id"] for i in more}
        group[2] += more
    # Always written, so a run that can't make picks doesn't leave the last run's list looking current.
    files["discovery.tsv"] = model.groups_tsv(data, [(g[0], g[1], g[2]) for g in groups])
    files["liked-buckets.tsv"] = model.buckets_tsv(data)
    lo, hi = data.energy_cuts
    print(f"Liked Songs buckets (energy cuts {lo:.2f} / {hi:.2f}): "
          + ", ".join(f"{b} {n}" for b, n in data.bucket_counts.items()))
    for old in folder.glob("weights-discovery-*.tsv"):  # a bucket from an earlier run that no longer exists
        if old.name not in files:
            old.unlink()
    for filename, text in files.items():
        (folder / filename).write_text(text, encoding="utf-8")
        _to_drive(text, filename)
    print(f"Wrote {', '.join(files)} to {folder}")
    return 0


def _to_drive(text, filename="catalog.tsv"):
    """Best effort: the file is already written locally, so a Drive problem is a warning, never a failure."""
    from .. import gdrive
    if os.environ.get("RECOMMENDER_NO_DRIVE"):
        return
    try:
        drive = gdrive.from_env()
        if drive is None:
            return
        drive.folder_path = ["Recommender", "taste"]
        print(f"Google Drive copy: {drive.put_tsv(filename, text)}")
    except Exception as error:  # noqa: BLE001 - any failure here must not lose the run's results
        logging.getLogger(__name__).warning("Google Drive copy of %s failed: %s", filename, error)

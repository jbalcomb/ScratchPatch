"""`python -m recommender screens <command>`: lists read from phone screen recordings.

  import VIDEO|FOLDER   read one recording, or every new one in a folder (each file is read once)
       --app spotify|youtube|generic   which app's screen it is (default spotify)
       --name "Road Trip Mix"          the list's name (default: the file name)
       --again                         read a file again even if it was read before
       --tsv FILE                      also write the list to a TSV file
  list                  every list read so far
  show ID [--tsv FILE]  one list, row by row
  resolve [ID]          Spotify lists: look each row up and store its track URI (needs sign-in);
                        without ID, every Spotify list with unmatched rows
  compress-test VIDEO|FOLDER
                        how small a recording can get and still read the same: smaller copies
                        (codec, compression, frame rate, width) are read and compared with the
                        original's list; nothing is saved (screens/compress.py)
       --variant h265:28:12:1080       test only these (codec:crf:fps:width; repeat it)
       --jobs 4                        read this many copies at once
       --keep DIR                      keep the copies and frames there
       --csv FILE                      every number, for a spreadsheet
  serve                 the screens service: recordings in over HTTP from the phone (TaskDeck's
                        Playlist recording job), lists out (screens/server.py)
       --port 8101      listens on 127.0.0.1 only; Tailscale Serve (port 8447) is the way in
"""

import logging
import os
import sys
from pathlib import Path

from . import pipeline, store
from .frames import FrameError
from .ocr import OcrError


def add_parser(sub):
    screens = sub.add_parser("screens", help="lists read from phone screen recordings")
    screens.add_argument("command", choices=["import", "list", "show", "resolve", "compress-test", "serve"])
    screens.add_argument("target", nargs="?", help="import: video file or folder; show/resolve: list id")
    screens.add_argument("--app", default="spotify", choices=sorted(pipeline.parsers.PARSERS))
    screens.add_argument("--name", help="import: the list's name (default: the file name)")
    screens.add_argument("--again", action="store_true", help="import: read files read before; resolve: redo matches")
    screens.add_argument("--fps", type=float, default=3.0, help="import: frames read per second of video")
    screens.add_argument("--tsv", help="import/show: also write the list to this TSV file")
    screens.add_argument("--port", type=int, default=8101, help="serve: the port on 127.0.0.1")
    screens.add_argument("--variant", action="append", help="compress-test: codec:crf:fps:width (repeatable)")
    screens.add_argument("--jobs", type=int, default=1, help="compress-test: copies read at once")
    screens.add_argument("--keep", help="compress-test: keep the copies and frames in this folder")
    screens.add_argument("--csv", help="compress-test: write every number to this CSV file")
    return screens


def run(args, spotify_store, make_client):
    db = spotify_store.db
    store.ensure(db)
    if args.command == "serve":
        from . import server
        home = spotify_store.path.parent
        from .. import gdrive
        drive = gdrive.from_env()
        logging.getLogger(__name__).info("Google Drive copies: %s", "on" if drive else "off (drive login to turn on)")
        screens = server.Screens(spotify_store.path, home / "screens" / "uploads",
                                 os.environ.get("RECOMMENDER_TOKEN", ""), drive=drive).start()
        if not screens.token:
            logging.getLogger(__name__).warning("RECOMMENDER_TOKEN isn't set: anyone on the tailnet can upload")
        httpd = server.serve(screens, port=args.port)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    if args.command == "compress-test":
        from . import compress
        if not args.target:
            print("compress-test needs a video file or folder", file=sys.stderr)
            return 2
        try:
            variants = [compress.Variant.parse(v) for v in args.variant] if args.variant else None
            return compress.run(args.target, args.app, variants=variants, keep=args.keep, jobs=args.jobs,
                                csv_path=args.csv, fps=args.fps)
        except ValueError as error:
            print(error, file=sys.stderr)
            return 2
        except (FrameError, OcrError) as error:
            print(error, file=sys.stderr)
            return 1
    if args.command == "import":
        if not args.target:
            print("import needs a video file or folder", file=sys.stderr)
            return 2
        files = pipeline.videos(args.target)
        if not files:
            print(f"no videos in {args.target}", file=sys.stderr)
            return 1
        for path in files:
            try:
                done = pipeline.import_video(db, path, args.app, list_name=args.name if len(files) == 1 else None,
                                             again=args.again, fps=args.fps)
            except (FrameError, OcrError) as error:
                print(f"{path.name}: {error}", file=sys.stderr)
                return 1
            if done is None:
                print(f"{path.name}: read before, skipped (--again to read it again)")
                continue
            capture_id, rows, stats = done
            print(f"{path.name}: list {capture_id}, {len(rows)} rows from {stats['frames_read']} frames")
            for warning in stats["warnings"]:
                print(f"  warning: {warning}")
            if args.tsv:
                _write_tsv(db, capture_id, args.tsv if len(files) == 1 else f"{Path(args.tsv).stem}-{capture_id}.tsv")
        return 0
    if args.command == "list":
        for row in db.execute("SELECT id, service, list_name, items, read_at, video, "
                              "(SELECT COUNT(track_uri) FROM screen_items i WHERE i.capture_id = c.id) matched "
                              "FROM screen_captures c ORDER BY id"):
            print(f"{row['id']:>4}  {row['service']:<8} {row['items']:>4} rows  {row['matched']:>4} matched  "
                  f"{row['read_at'][:16]}  {row['list_name']}  ({row['video']})")
        return 0
    if args.command == "show":
        capture_id = _id(args)
        if capture_id is None:
            return 2
        if args.tsv:
            _write_tsv(db, capture_id, args.tsv)
        for row in store.items(db, capture_id):
            flag = " ?" if row["frames"] == 1 else ""
            print(f"{row['position']:>4}. {row['title']} — {row['subtitle']}  {row['track_uri'] or ''}{flag}")
        return 0
    if args.command == "resolve":
        from .resolve import resolve_capture
        if args.target:
            ids = [_id(args)]
        else:
            ids = [r[0] for r in db.execute(
                "SELECT DISTINCT c.id FROM screen_captures c JOIN screen_items i ON i.capture_id = c.id "
                "WHERE c.service = 'spotify' AND i.track_uri IS NULL")]
        client = make_client()
        for capture_id in ids:
            matched, unmatched = resolve_capture(client, spotify_store, capture_id, again=args.again)
            print(f"list {capture_id}: {matched} matched, {unmatched} not found")
        return 0
    return 2


def _id(args):
    try:
        return int(args.target)
    except (TypeError, ValueError):
        print(f"{args.command} needs a list id (see: screens list)", file=sys.stderr)
        return None


def _write_tsv(db, capture_id, path):
    Path(path).write_text(pipeline.to_tsv(db, capture_id), encoding="utf-8")
    logging.getLogger(__name__).info("wrote %s", path)
    print(f"  wrote {path}")

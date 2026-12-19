"""Command line: `python -m recommender run`, `... spotify <command>`, `... context <command>`,
`... screens <command>` (lists read from phone screen recordings; see screens/cli.py),
`... taste <command>` (the song catalog; see taste/cli.py).

  run              what Docker runs: the Spotify capture loop plus the context service

spotify commands:

  login            sign in to Spotify (once; again every six months)
  status           sign-in state and what's in the store
  run              the capture loop: player, recently played, daily library (Docker runs this)
  poll             one look at the player
  recent           one recently-played sync
  library          one library sync (top items, Liked Songs, followed artists, playlists)
  import-history   load a privacy data export (folder, .zip or .json)

Settings come from the environment:

  SPOTIFY_CLIENT_ID     your app's Client ID (developer.spotify.com/dashboard). Not a secret
                        with PKCE, but keep it in ~/.config/secrets.env with the rest.
  SPOTIFY_REDIRECT_URI  default http://127.0.0.1:8899/callback; must match the app's setting
  SPOTIFY_TOKEN_FILE    default ~/.config/recommender/spotify-token.json
  RECOMMENDER_HOME      data folder, default ~/recommender (the store is recommender.db there)

context commands (boost button, phone location, Wi-Fi, machine activity; see context/server.py):

  serve            only the context service (no capture loop)
  token            make a new random token to put in secrets.env as RECOMMENDER_TOKEN
  now              the context right now, with the signals behind it (or --at TIME)
  timeline         every captured play with its context and boosts, as TSV (--since DATE)

  RECOMMENDER_TOKEN   the token the phone and the activity agents send
  CONTEXT_PORT        default 8100 (listens on 127.0.0.1 only; Tailscale is the way in)
  CONTEXT_SETTINGS    default $RECOMMENDER_HOME/context.json (places, home Wi-Fi, machines)
"""

import argparse
import csv
import json
import secrets
import logging
import os
import sys
from pathlib import Path

from .context import classify
from .context import server as context_server
from .context import store as context_store
from .screens import cli as screens_cli
from .taste import cli as taste_cli
from .spotify import auth, capture, daemon, history
from .spotify.client import Client, SpotifyError
from .spotify.store import Store, utc


def main(argv=None):
    parser = argparse.ArgumentParser(prog="recommender")
    sub = parser.add_subparsers(dest="service", required=True)
    spotify = sub.add_parser("spotify")
    spotify.add_argument("command", choices=["login", "status", "run", "poll", "recent", "library",
                                             "import-history"])
    spotify.add_argument("path", nargs="?", help="import-history: the export folder, .zip or .json")
    spotify.add_argument("--db", help="SQLite file (default: $RECOMMENDER_HOME/recommender.db)")
    spotify.add_argument("--no-listen", action="store_true",
                         help="login: don't start the callback server; paste the address instead")
    spotify.add_argument("-v", "--verbose", action="store_true")
    context = sub.add_parser("context")
    context.add_argument("command", choices=["serve", "token", "now", "timeline"])
    context.add_argument("--db", help="SQLite file (default: $RECOMMENDER_HOME/recommender.db)")
    context.add_argument("--at", help="now: the moment to classify (ISO time, default now)")
    context.add_argument("--since", help="timeline: first day (YYYY-MM-DD), default everything")
    context.add_argument("-v", "--verbose", action="store_true")
    run = sub.add_parser("run", help="capture loop + context service (what Docker runs)")
    run.add_argument("--db")
    run.add_argument("-v", "--verbose", action="store_true")
    drive = sub.add_parser("drive", help="copies of the lists in Google Drive (gdrive.py)")
    drive.add_argument("command", choices=["login", "status", "upload"])
    drive.add_argument("files", nargs="*", help="upload: TSV files")
    drive.add_argument("-v", "--verbose", action="store_true")
    screens = screens_cli.add_parser(sub)
    screens.add_argument("--db", help="SQLite file (default: $RECOMMENDER_HOME/recommender.db)")
    screens.add_argument("-v", "--verbose", action="store_true")
    taste = taste_cli.add_parser(sub)
    taste.add_argument("--db", help="SQLite file (default: $RECOMMENDER_HOME/recommender.db)")
    taste.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    if args.service == "run":
        args.command = "run"
    if args.service == "drive":
        from . import gdrive
        try:
            return gdrive.cli(args.command, args.files)
        except gdrive.DriveError as error:
            print(error, file=sys.stderr)
            return 1

    logging.basicConfig(level=logging.INFO if args.verbose or args.command in ("run", "serve", "features") else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    home = Path(os.environ.get("RECOMMENDER_HOME", Path.home() / "recommender"))
    db_path = Path(args.db) if args.db else home / "recommender.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    token_file = Path(os.environ.get("SPOTIFY_TOKEN_FILE",
                                     Path.home() / ".config" / "recommender" / "spotify-token.json"))
    client_id = os.environ.get("SPOTIFY_CLIENT_ID", "")
    if args.service == "context" and args.command == "token":
        print(secrets.token_urlsafe(24))
        return 0
    settings_path = Path(os.environ.get("CONTEXT_SETTINGS", home / "context.json"))
    if args.service == "context":
        return _context(args, db_path, settings_path, token_file, client_id)
    if args.service == "run":
        return _run_all(db_path, settings_path, token_file, client_id)

    store = Store(db_path)
    try:
        if args.service in ("screens", "taste"):
            def make_client():
                if not client_id:
                    raise auth.SignInError("SPOTIFY_CLIENT_ID is not set (see README: Setup).")
                tokens = auth.TokenStore(token_file, client_id)
                if not tokens.signed_in():
                    raise auth.SignInError("not signed in (python -m recommender spotify login)")
                return Client(tokens)
            cli = screens_cli if args.service == "screens" else taste_cli
            return cli.run(args, store, make_client)
        if args.command == "import-history":
            if not args.path:
                parser.error("import-history needs the export's path")
            files, added = history.import_history(store, args.path)
            print(f"{files} files read, {added} plays added")
            return 0
        if not client_id and args.command != "status":
            print("SPOTIFY_CLIENT_ID is not set (see README: Setup).", file=sys.stderr)
            return 2

        tokens = auth.TokenStore(token_file, client_id)
        if args.command == "login":
            redirect = os.environ.get("SPOTIFY_REDIRECT_URI", auth.DEFAULT_REDIRECT)
            scopes = auth.login(tokens, redirect, listen=not args.no_listen)
            print(f"Signed in. Tokens saved to {token_file}.\nScopes: {scopes}")
            return 0
        if args.command == "status":
            return _status(tokens, store, token_file)

        client = Client(tokens)
        if args.command == "run":
            daemon.run(client, store, tokens)
        elif args.command == "poll":
            playing = capture.poll_player(client, store)
            segment = store.open_segment()
            print(json.dumps(dict(segment) if segment else None, indent=2) if playing or segment
                  else "Nothing playing.")
        elif args.command == "recent":
            print(f"{capture.sync_recent(client, store)} new plays")
        elif args.command == "library":
            print(json.dumps(capture.sync_library(client, store), indent=2))
            store.set("library_synced_at", utc())
        print(f"({client.requests} API requests)", file=sys.stderr)
        return 0
    except (auth.SignInError, SpotifyError) as error:
        print(error, file=sys.stderr)
        return 1
    finally:
        store.close()


def _status(tokens, store, token_file):
    if tokens.signed_in():
        print(f"Signed in ({token_file}); sign-in runs out in {tokens.days_left():.0f} days.")
    else:
        print(f"Not signed in (no tokens in {token_file}). Run: python -m recommender spotify login")
    for key in ("recent_synced_at", "library_synced_at"):
        print(f"{key}: {store.get(key) or 'never'}")
    for name, value in store.summary().items():
        print(f"  {name:<22} {value}")
    return 0


def _context_app(db_path, settings_path, client):
    token = os.environ.get("RECOMMENDER_TOKEN", "")
    if not token:
        print("RECOMMENDER_TOKEN is not set: nothing can report in. Make one with "
              "`python -m recommender context token` and add it to ~/.config/secrets.env.", file=sys.stderr)
    return context_server.App(db_path, token, settings_path, client)


def _port():
    return int(os.environ.get("CONTEXT_PORT", context_server.DEFAULT_PORT))


def _run_all(db_path, settings_path, token_file, client_id):
    """The capture loop in this thread and the context service beside it, sharing one Spotify client."""
    store = Store(db_path)  # creates the Spotify tables before the service's first connection
    client = tokens = None
    if client_id:
        tokens = auth.TokenStore(token_file, client_id)
        client = Client(tokens)
    else:
        print("SPOTIFY_CLIENT_ID is not set: running the context service only.", file=sys.stderr)
    server = context_server.serve_in_background(_context_app(db_path, settings_path, client), port=_port())
    try:
        if client is not None:
            daemon.run(client, store, tokens)
        else:
            daemon._stop_on_signals().wait()
    finally:
        server.shutdown()
        store.close()
    return 0


def _context(args, db_path, settings_path, token_file, client_id):
    Store(db_path).close()  # make sure the Spotify tables exist too
    if args.command == "serve":
        client = Client(auth.TokenStore(token_file, client_id)) if client_id else None
        server = context_server.serve(_context_app(db_path, settings_path, client), port=_port())
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        return 0
    db = context_store.connect(db_path)
    try:
        settings = classify.load_settings(settings_path)
        if args.command == "now":
            print(json.dumps(classify.context_at(db, args.at, settings), indent=2))
        elif args.command == "timeline":
            _timeline(db, settings, args.since, sys.stdout)
    finally:
        db.close()
    return 0


TIMELINE_COLUMNS = ["segment_id", "started", "track_uri", "track", "artist", "device", "ended_by", "fraction_heard",
                    "boost", "context", "place", "home_wifi", "speed_kmh", "active_machines"]


def _timeline(db, settings, since, out):
    """Each play the player poll saw, with its context at the start and its boosts. TSV."""
    writer = csv.writer(out, delimiter="\t", lineterminator="\n")
    writer.writerow(TIMELINE_COLUMNS)
    rows = db.execute(
        """SELECT p.*, COALESCE(b.boost, 0) AS boost FROM segment_plays p
           LEFT JOIN segment_boosts b ON b.segment_id = p.id
           WHERE p.first_seen >= ? ORDER BY p.first_seen""", (since or "",))
    for r in rows:
        c = classify.context_at(db, r["first_seen"], settings)
        fraction = r["fraction_heard"]
        writer.writerow([r["id"], r["first_seen"], r["track_uri"], r["track_name"], r["artist_name"], r["device_name"],
                         r["ended_by"], f"{fraction:.2f}" if fraction is not None else "", r["boost"], c["label"],
                         c["place"], "" if c["home_wifi"] is None else int(c["home_wifi"]), c["speed_kmh"] or "",
                         " ".join(c["active_machines"])])

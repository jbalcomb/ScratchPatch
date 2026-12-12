"""Command line: `python -m recommender spotify <command>` and `python -m recommender screens <command>`
(lists read from phone screen recordings; see screens/cli.py).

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
"""

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from .screens import cli as screens_cli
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
    screens = screens_cli.add_parser(sub)
    screens.add_argument("--db", help="SQLite file (default: $RECOMMENDER_HOME/recommender.db)")
    screens.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO if args.verbose or args.command in ("run", "serve") else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    home = Path(os.environ.get("RECOMMENDER_HOME", Path.home() / "recommender"))
    db_path = Path(args.db) if args.db else home / "recommender.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    token_file = Path(os.environ.get("SPOTIFY_TOKEN_FILE",
                                     Path.home() / ".config" / "recommender" / "spotify-token.json"))
    client_id = os.environ.get("SPOTIFY_CLIENT_ID", "")

    store = Store(db_path)
    try:
        if args.service == "screens":
            def make_client():
                if not client_id:
                    raise auth.SignInError("SPOTIFY_CLIENT_ID is not set (see README: Setup).")
                return Client(auth.TokenStore(token_file, client_id))
            return screens_cli.run(args, store, make_client)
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

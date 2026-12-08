"""python -m keys_service <command>

  serve [--host 127.0.0.1] [--port 8098]   run the service (what the container does)
  pair                                     show a one-time code to connect a device (10 minutes)
  devices                                  list connected devices
  revoke <device id>                       disconnect a device (its token stops working at once)
  history [n]                              who changed what, newest first (never values)

The data folder is $TASKDECK_KEYS_HOME (default ~/taskdeck-keys).
"""

import argparse
import logging
import os
import sys
import time
from pathlib import Path

from .server import make_server
from .store import CODE_MINUTES, KeysError, Store


def _when(stamp):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) if stamp else "-"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="keys_service", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8098)
    sub.add_parser("pair")
    sub.add_parser("devices")
    sub.add_parser("revoke").add_argument("device")
    sub.add_parser("history").add_argument("n", type=int, nargs="?", default=30)
    args = parser.parse_args(argv)

    store = Store(Path(os.environ.get("TASKDECK_KEYS_HOME", Path.home() / "taskdeck-keys")))
    try:
        if args.command == "serve":
            logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
            server = make_server(store, args.host, args.port)
            logging.getLogger("keys_service").info("taskdeck-keys on http://%s:%d", args.host, server.server_address[1])
            server.serve_forever()
        elif args.command == "pair":
            code = store.new_code()
            print(f"In TaskDeck: Settings > Credentials > Connect, then enter  {code[:4]}-{code[4:]}")
            print(f"(works once, for {CODE_MINUTES} minutes)")
        elif args.command == "devices":
            for d in store.devices():
                state = f"disconnected {_when(d['revoked'])}" if d["revoked"] else f"last seen {_when(d['last_seen'])}"
                print(f"{d['id']}  {d['name']:<24} connected {_when(d['created'])}, {state}")
        elif args.command == "revoke":
            store.revoke(args.device)
            print(f"Disconnected {args.device}.")
        elif args.command == "history":
            for h in store.history(args.n):
                print(f"{_when(h['at'])}  {h['device']:<24} {h['action']:<8} {h['kind'] or ''} {h['name'] or ''}")
    except KeysError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

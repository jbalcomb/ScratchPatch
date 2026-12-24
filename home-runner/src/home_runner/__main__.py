"""`python -m home_runner serve | key | scheduled JOB [name=value ...]`.

  serve   start the API (default 127.0.0.1:8765; put `tailscale serve` in front of it)
  key     print the access key, creating it first if needed (--new replaces it)
  scheduled  for timers: start the job in the running Home Runner, follow it, report how it went (scheduled.py)
"""

import argparse
import logging
import os
import secrets
import sys
from pathlib import Path

from . import registry, scheduled
from .runs import Runner
from .server import make_server

PROJECT = Path(__file__).resolve().parents[2]
DEFAULT_KEY_FILE = Path.home() / ".config" / "home-runner" / "key"


def main(argv=None):
    parser = argparse.ArgumentParser(prog="home_runner")
    parser.add_argument("command", choices=["serve", "key", "scheduled"])
    parser.add_argument("job", nargs="*", help="scheduled: the job, then its parameters as name=value")
    parser.add_argument("--host", default="127.0.0.1",
                        help="address to listen on (default %(default)s; or the machine's 100.x Tailscale address)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--jobs", type=Path, default=PROJECT / "jobs.toml")
    parser.add_argument("--data", type=Path, default=PROJECT / "data")
    parser.add_argument("--key-file", type=Path, default=DEFAULT_KEY_FILE)
    parser.add_argument("--log-file", help="append the log here instead of printing it")
    parser.add_argument("--new", action="store_true", help="key: replace the existing key")
    parser.add_argument("--notify", metavar="CHANNEL", help="scheduled: report every ending on this CrossMess channel")
    parser.add_argument("--creds", help="scheduled: the CrossMess sender's credentials file")
    parser.add_argument("--start-within", type=float, default=60, metavar="MINUTES",
                        help="scheduled: cancel the run if it's still queued after this long (default %(default)s)")
    args = parser.parse_args(argv)
    if (args.command == "scheduled") != bool(args.job) or any("=" not in p for p in args.job[1:]):
        parser.error("give a job, then name=value parameters, to `scheduled` only")
    if bool(args.notify) != bool(args.creds):
        parser.error("--notify and --creds go together")

    if args.command == "key":
        print(load_key(args.key_file, replace=args.new))
        return 0

    if args.command == "scheduled":
        send = scheduled.crossmess(args.notify, args.creds) if args.notify else None
        return scheduled.main(f"http://{args.host}:{args.port}", load_key(args.key_file), args.job[0],
                              dict(p.split("=", 1) for p in args.job[1:]), args.start_within * 60, send)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        filename=args.log_file, encoding="utf-8")
    key = load_key(args.key_file)
    jobs = registry.load(args.jobs)
    runner = Runner(jobs, args.data)
    server = make_server(runner, key, args.host, args.port)
    logging.info("home-runner on http://%s:%d with %d jobs from %s", args.host, args.port, len(jobs), args.jobs)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def load_key(path, replace=False):
    if replace or not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(secrets.token_urlsafe(24))
    return path.read_text(encoding="utf-8").strip()


if __name__ == "__main__":
    sys.exit(main())

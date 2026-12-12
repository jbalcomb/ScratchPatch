"""The long-running capture loop (what the Docker container runs).

  player   every 30 s while something plays, every 60 s when idle
  recent   every 20 min (recently-played keeps only 50 plays: about 2.5 hours of music)
  library  once a day (top items, Liked Songs, followed artists, playlists)

A failing job is logged and tried again at its next turn. If the sign-in is gone (refresh
token expired or revoked), every job waits an hour between tries, so running `login`
again is enough to bring it back; no restart needed.
"""

import logging
import signal
import threading
import time

from .auth import SignInError
from .capture import poll_player, sync_library, sync_recent
from .client import AuthError
from .store import to_ms, utc

log = logging.getLogger(__name__)

PLAYER_PLAYING = 30
PLAYER_IDLE = 60
RECENT_EVERY = 20 * 60
LIBRARY_EVERY = 24 * 3600
SIGNED_OUT_WAIT = 3600
TOKEN_WARN_DAYS = 14


def run(client, store, tokens, *, stop=None, clock=time.time):
    stop = stop or _stop_on_signals()
    last_library = store.get("library_synced_at")
    due = {
        "player": clock(),
        "recent": clock(),
        # After a restart, don't redo the daily sync if it ran recently.
        "library": clock() if not last_library else _epoch(last_library) + LIBRARY_EVERY,
        "token_check": clock(),
    }
    log.info("capture loop started")
    while not stop.is_set():
        job = min(due, key=due.get)
        wait = due[job] - clock()
        if wait > 0 and stop.wait(wait):
            break
        try:
            due[job] = clock() + _run_job(job, client, store, tokens)
        except (AuthError, SignInError) as error:
            log.error("%s: %s (waiting %d min; run login to fix)", job, error, SIGNED_OUT_WAIT // 60)
            for name in due:
                due[name] = max(due[name], clock() + SIGNED_OUT_WAIT)
        except Exception:  # keep the loop alive; the next turn may work
            log.exception("%s failed", job)
            due[job] = clock() + (PLAYER_IDLE if job == "player" else 15 * 60)
    log.info("capture loop stopped")


def _run_job(job, client, store, tokens):
    if job == "player":
        return PLAYER_PLAYING if poll_player(client, store) else PLAYER_IDLE
    if job == "recent":
        added = sync_recent(client, store)
        if added:
            log.info("recently played: %d new", added)
        return RECENT_EVERY
    if job == "library":
        log.info("library sync: %s", sync_library(client, store))
        store.set("library_synced_at", utc())
        store.commit()
        return LIBRARY_EVERY
    if job == "token_check":
        days = tokens.days_left()
        if days is not None and days < TOKEN_WARN_DAYS:
            log.warning("Spotify sign-in runs out in %.0f days; run login again before then", days)
        return 24 * 3600
    raise ValueError(job)


def _epoch(iso):
    return to_ms(iso) / 1000


def _stop_on_signals():
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    return stop

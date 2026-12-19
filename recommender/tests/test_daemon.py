import threading

from fakes import FakeClient, player
from recommender.spotify import daemon
from recommender.spotify.client import AuthError
from recommender.spotify.store import Store


class Tokens:
    def days_left(self):
        return 100


def test_loop_runs_jobs_and_survives_signed_out():
    s = Store(":memory:")
    stop = threading.Event()
    now = [0.0]
    ran = []

    def recent(_params):
        ran.append("recent")
        raise AuthError(401, "revoked", "/me/player/recently-played")

    def play(_params):
        ran.append("player")
        if ran.count("player") >= 3:
            stop.set()
        return player(1, 1000 * len(ran))

    client = FakeClient({"/me/player": play, "/me/player/recently-played": recent})
    # Fake waiting: jump the clock instead of sleeping.
    stop_wait = stop.wait
    stop.wait = lambda seconds: (now.__setitem__(0, now[0] + seconds), stop_wait(0))[1]
    s.set("library_synced_at", "2026-12-12T00:00:00.000Z")   # library not due
    daemon.run(client, s, Tokens(), stop=stop, clock=lambda: now[0] + 1765497600.0)
    assert ran[:2] == ["player", "recent"]
    # After the auth error everything waits an hour, so the next player poll is an hour later.
    assert now[0] >= daemon.SIGNED_OUT_WAIT

"""Context capture: store, classifier, boost and the HTTP service. Made-up places and data only."""

import base64
import importlib.util
import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from fakes import FakeClient, player
from recommender.context import boost, classify, server, store
from recommender.spotify import capture
from recommender.spotify.store import Store

HOME = {"lat": 40.0, "lon": -105.0, "radius_m": 150}
GYM = {"lat": 40.05, "lon": -105.0, "radius_m": 120}
SETTINGS = {**classify.DEFAULTS, "places": {"home": HOME, "gym": GYM}, "home_ssids": ["HomeNet"],
            "machines": {"coding-ws": "lab", "htpc": "couch", "laptop-1": "laptop"}}


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "r.db"
    Store(path).close()
    conn = store.connect(path)
    yield conn
    conn.close()


def loc(db, at, lat, lon, **kw):
    store.add_location(db, at=at, device="phone", lat=lat, lon=lon, **kw)


# --- classifier ---

def test_distance_and_place():
    assert 5500 < classify.distance_m(40.0, -105.0, 40.05, -105.0) < 5600
    assert classify.place_of(40.0005, -105.0, 20, SETTINGS["places"]) == "home"
    assert classify.place_of(40.02, -105.0, 20, SETTINGS["places"]) is None


def test_unknown_with_nothing(db):
    assert classify.context_at(db, "2026-12-12T12:00:00Z", SETTINGS)["label"] == "unknown"


def test_driving_from_speed_field_and_from_distance(db):
    loc(db, "2026-12-12T12:00:00Z", 40.02, -105.0, acc_m=10, vel_kmh=60, conn="m")
    assert classify.context_at(db, "2026-12-12T12:01:00Z", SETTINGS)["label"] == "driving"
    # No speed field: two fixes 1.1 km apart one minute apart = ~66 km/h.
    loc(db, "2026-12-12T13:00:00Z", 40.02, -105.0, acc_m=10)
    loc(db, "2026-12-12T13:01:00Z", 40.03, -105.0, acc_m=10)
    c = classify.context_at(db, "2026-12-12T13:01:30Z", SETTINGS)
    assert c["label"] == "driving" and c["speed_kmh"] > 50


def test_gym_out_and_stale_location(db):
    loc(db, "2026-12-12T12:00:00Z", 40.05, -105.0, acc_m=10)
    assert classify.context_at(db, "2026-12-12T12:05:00Z", SETTINGS)["label"] == "gym"
    loc(db, "2026-12-12T14:00:00Z", 40.02, -105.0, acc_m=10)
    assert classify.context_at(db, "2026-12-12T14:05:00Z", SETTINGS)["label"] == "out"
    assert classify.context_at(db, "2026-12-12T15:00:00Z", SETTINGS)["label"] == "unknown"  # 60 min old


def test_home_lab_couch_by_machine(db):
    loc(db, "2026-12-12T12:00:00Z", 40.0, -105.0, acc_m=10, conn="w", ssid="HomeNet")
    assert classify.context_at(db, "2026-12-12T12:01:00Z", SETTINGS)["label"] == "home"
    store.machine_heartbeat(db, machine="coding-ws", state="active", at="2026-12-12T12:02:00Z")
    store.machine_heartbeat(db, machine="coding-ws", state="active", at="2026-12-12T12:03:00Z")
    c = classify.context_at(db, "2026-12-12T12:03:30Z", SETTINGS)
    assert c["label"] == "lab" and c["home_wifi"] is True and c["active_machines"] == ["coding-ws"]
    # Idle for 6 minutes: the active stretch is trimmed back to the last input.
    store.machine_heartbeat(db, machine="coding-ws", state="idle", at="2026-12-12T12:09:00Z", idle_s=360)
    rows = db.execute("SELECT state, started_at, last_seen FROM machine_sessions ORDER BY id").fetchall()
    assert [r["state"] for r in rows] == ["active", "idle"]
    assert rows[1]["started_at"] == "2026-12-12T12:03:00.000Z"
    store.machine_heartbeat(db, machine="htpc", state="active", at="2026-12-12T12:10:00Z")
    assert classify.context_at(db, "2026-12-12T12:10:10Z", SETTINGS)["label"] == "couch"


def test_wifi_rules(db):
    # On mobile data at the home location's edge: not home Wi-Fi.
    loc(db, "2026-12-12T12:00:00Z", 40.0, -105.0, acc_m=10, conn="m")
    assert classify.context_at(db, "2026-12-12T12:01:00Z", SETTINGS)["home_wifi"] is False
    # Wi-Fi without an SSID (Android) inside home: home Wi-Fi.
    loc(db, "2026-12-12T12:05:00Z", 40.0, -105.0, acc_m=10, conn="w")
    assert classify.context_at(db, "2026-12-12T12:06:00Z", SETTINGS)["home_wifi"] is True
    # A newer explicit Wi-Fi event wins: disconnected.
    store.add_wifi_event(db, at="2026-12-12T12:07:00Z", device="phone", connected=False)
    assert classify.context_at(db, "2026-12-12T12:08:00Z", SETTINGS)["home_wifi"] is False
    # Home Wi-Fi with a stale location still means home (the Wi-Fi event is fresh).
    store.add_wifi_event(db, at="2026-12-12T13:00:00Z", device="phone", connected=True, ssid="HomeNet")
    assert classify.context_at(db, "2026-12-12T13:01:00Z", SETTINGS)["label"] == "home"


def test_driving_never_on_home_wifi(db):
    loc(db, "2026-12-12T12:00:00Z", 40.0, -105.0, acc_m=10, vel_kmh=30, conn="w", ssid="HomeNet")
    assert classify.context_at(db, "2026-12-12T12:00:30Z", SETTINGS)["label"] == "home"


# --- boost ---

def test_boost_from_player_links_to_segment_and_counts(tmp_path):
    path = tmp_path / "r.db"
    s = Store(path)
    capture.poll_player(FakeClient({"/me/player": player(7, 60_000)}), s, now="2026-12-12T12:00:00.000Z")
    s.close()
    db = store.connect(path)
    client = FakeClient({"/me/player": player(7, 90_000)})
    first = boost.boost(db, client, SETTINGS, now="2026-12-12T12:00:30Z")
    second = boost.boost(db, client, SETTINGS, amount=2, now="2026-12-12T12:00:40Z")
    assert first["track"] == "Song 7" and first["this_play"] == 1
    assert second["this_play"] == 3 and second["total"] == 3
    row = db.execute("SELECT * FROM boosts ORDER BY id LIMIT 1").fetchone()
    assert row["segment_id"] == 1 and row["progress_ms"] == 90_000 and row["seen_by"] == "player"
    assert json.loads(row["context"])["label"] == "unknown"
    assert tuple(db.execute("SELECT boost, taps FROM segment_boosts").fetchone()) == (3, 2)


def test_boost_falls_back_to_last_poll_then_gives_up(tmp_path):
    path = tmp_path / "r.db"
    s = Store(path)
    capture.poll_player(FakeClient({"/me/player": player(3, 10_000)}), s, now="2026-12-12T12:00:00.000Z")
    s.close()
    db = store.connect(path)

    def broken(_params):
        raise OSError("network down")

    result = boost.boost(db, FakeClient({"/me/player": broken}), SETTINGS, now="2026-12-12T12:01:00Z")
    assert result["uri"] == "spotify:track:t3"
    assert db.execute("SELECT seen_by FROM boosts").fetchone()[0] == "segment"
    with pytest.raises(boost.NothingPlaying):  # the poll is 10 minutes old
        boost.boost(db, None, SETTINGS, now="2026-12-12T12:10:00Z")


# --- HTTP service ---

@pytest.fixture
def service(tmp_path):
    path = tmp_path / "r.db"
    Store(path).close()
    (tmp_path / "context.json").write_text(json.dumps(SETTINGS))
    client = FakeClient({"/me/player": lambda _p: player(5, 30_000)})
    srv = server.serve(server.App(path, "s3cret", tmp_path / "context.json", client), port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", path
    srv.shutdown()


def call(url, method="GET", body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


BEARER = {"Authorization": "Bearer s3cret"}


def test_service_auth_and_page(service):
    base, _ = service
    assert call(base + "/health") == (200, b"ok")
    assert b"<button id=\"boost\">" in call(base + "/")[1]
    assert call(base + "/api/status")[0] == 401
    assert call(base + "/api/status", headers={"Authorization": "Bearer nope"})[0] == 401
    assert call(base + "/api/status?token=s3cret")[0] == 200


def test_service_boost(service):
    base, _ = service
    status, body = call(base + "/api/boost", "POST", {}, BEARER)
    assert status == 200 and json.loads(body)["track"] == "Song 5"


def test_service_owntracks_basic_auth(service):
    base, path = service
    basic = {"Authorization": "Basic " + base64.b64encode(b"james:s3cret").decode(), "X-Limit-D": "pixel"}
    msg = {"_type": "location", "lat": 40.0, "lon": -105.0, "tst": 1765540800, "acc": 12, "conn": "w",
           "tid": "jb", "inregions": ["Home"]}
    status, body = call(base + "/owntracks", "POST", msg, basic)
    assert status == 200 and json.loads(body) == []
    call(base + "/owntracks", "POST", msg, basic)  # resent by the app's queue: stored once
    call(base + "/owntracks", "POST", {"_type": "transition", "event": "leave", "desc": "Home",
                                       "tst": 1765541000, "wtst": 1, "acc": 10, "tid": "jb"}, basic)
    call(base + "/owntracks", "POST", {"_type": "lwt"}, basic)  # other types are ignored
    assert call(base + "/owntracks", "POST", msg)[0] == 401
    db = store.connect(path)
    assert tuple(db.execute("SELECT COUNT(*), MAX(device), MAX(conn) FROM locations").fetchone()) == (1, "pixel", "w")
    assert tuple(db.execute("SELECT event, region FROM region_events").fetchone()) == ("leave", "Home")


def test_service_activity_wifi_context(service):
    base, _ = service
    assert call(base + "/api/activity", "POST", {"machine": "htpc", "active": True, "idle_s": 3}, BEARER)[0] == 200
    assert call(base + "/api/activity", "POST", {"machine": "htpc", "state": "asleep"}, BEARER)[0] == 400
    assert call(base + "/api/wifi", "POST", {"connected": True, "ssid": "HomeNet"}, BEARER)[0] == 200
    status, body = call(base + "/api/context", headers=BEARER)
    c = json.loads(body)
    assert status == 200 and c["label"] == "couch" and c["home_wifi"] is True
    status, body = call(base + "/api/status", headers=BEARER)
    assert json.loads(body)["machines"]["htpc"]["state"] == "active"


# --- activity agent ---

def _load_agent():
    spec = importlib.util.spec_from_file_location(
        "activity_agent", Path(__file__).resolve().parents[1] / "agent" / "activity_agent.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_agent_reports_to_service(service, monkeypatch):
    base, path = service
    agent = _load_agent()
    monkeypatch.setattr(agent, "idle_seconds", lambda: 12.0)
    assert agent.main(["--url", base, "--token", "s3cret", "--machine", "laptop-1", "--once",
                       "--config", "/nonexistent"]) == 0
    monkeypatch.setattr(agent, "idle_seconds", lambda: 900.0)
    agent.main(["--url", base, "--token", "s3cret", "--machine", "laptop-1", "--once", "--config", "/nonexistent"])
    db = store.connect(path)
    assert [r[0] for r in db.execute("SELECT state FROM machine_sessions ORDER BY id")] == ["active", "idle"]


def test_agent_unreachable_returns_1():
    agent = _load_agent()
    assert agent.main(["--url", "http://127.0.0.1:9", "--token", "x", "--once", "--config", "/nonexistent"]) == 1

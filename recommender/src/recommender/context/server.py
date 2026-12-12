"""The context service: boost button, phone location, Wi-Fi and machine activity in.

Listens on 127.0.0.1:8097 only; Tailscale Serve on the workstation's name is the way in from the
phone and the other machines (https://imustai.tailc54221.ts.net:8448). Every endpoint but
/health and the page itself needs the token (RECOMMENDER_TOKEN), sent as any of:

  Authorization: Bearer <token>
  HTTP Basic auth with the token as the password (any user name; this is what OwnTracks sends)
  ?token=<token>

  GET  /                 the boost page: one big button (add it to the phone's home screen)
  GET  /health           "ok", no token
  POST /api/boost        {"amount": 1, "note": "..."}   -> what was boosted, or 409 nothing playing
  POST /owntracks        OwnTracks HTTP mode (location, transition); answers []
  POST /api/wifi         {"device": "phone", "connected": true, "ssid": "...", "at": optional}
  POST /api/activity     {"machine": "htpc", "active": true, "idle_s": 12, "app": optional}
  GET  /api/context      the context now (or ?at=2026-12-12T18:00:00Z), with the signals behind it
  GET  /api/status       when each source last reported
"""

import base64
import hmac
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from ..spotify.store import utc
from . import boost, classify, store

log = logging.getLogger(__name__)

DEFAULT_PORT = 8097
MAX_BODY = 256 * 1024


class App:
    """What the handler needs: where the store is, the token, settings, and a Spotify client (or None)."""

    def __init__(self, db_path, token, settings_path, client=None):
        self.db_path = db_path
        self.token = token
        self.settings_path = settings_path
        self.client = client

    def db(self):
        return store.connect(self.db_path)

    def settings(self):
        return classify.load_settings(self.settings_path)  # re-read each time: edits apply at once


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "recommender-context"

        def log_message(self, fmt, *args):
            log.debug("%s " + fmt, self.address_string(), *args)

        # --- plumbing ---

        def _send(self, status, body, content_type="application/json"):
            data = body if isinstance(body, bytes) else (
                body.encode() if isinstance(body, str) else json.dumps(body).encode())
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self):
            if not app.token:
                return False
            given = []
            header = self.headers.get("Authorization", "")
            if header.startswith("Bearer "):
                given.append(header[7:].strip())
            elif header.startswith("Basic "):
                try:
                    given.append(base64.b64decode(header[6:]).decode().split(":", 1)[1])
                except (ValueError, IndexError):
                    pass
            given += parse_qs(urlparse(self.path).query).get("token", [])
            return any(hmac.compare_digest(g.encode(), app.token.encode()) for g in given)

        def _json(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ValueError("body too large")
            raw = self.rfile.read(length) if length else b""
            return json.loads(raw) if raw.strip() else None

        def _route(self, method):
            url = urlparse(self.path)
            path = url.path.rstrip("/") or "/"
            if method == "GET" and path == "/health":
                return self._send(200, "ok", "text/plain")
            if method == "GET" and path in ("/", "/boost"):
                return self._send(200, PAGE, "text/html; charset=utf-8")
            if not self._authorized():
                if path == "/owntracks":  # make the app ask for the password
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="recommender"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                return self._send(401, {"ok": False, "error": "wrong or missing token"})
            routes = {("POST", "/api/boost"): self.boost, ("POST", "/owntracks"): self.owntracks,
                      ("POST", "/api/wifi"): self.wifi, ("POST", "/api/activity"): self.activity,
                      ("GET", "/api/context"): self.context, ("GET", "/api/status"): self.status}
            handler = routes.get((method, path))
            if handler is None:
                return self._send(404, {"ok": False, "error": "not found"})
            try:
                body = self._json() if method == "POST" else None
                db = app.db()
                try:
                    return handler(db, body, parse_qs(url.query))
                finally:
                    db.close()
            except (ValueError, KeyError, TypeError) as error:
                return self._send(400, {"ok": False, "error": f"bad request: {error}"})
            except Exception:
                log.exception("%s %s failed", method, path)
                return self._send(500, {"ok": False, "error": "server error (see the container log)"})

        def do_GET(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        # --- endpoints ---

        def boost(self, db, body, _query):
            body = body or {}
            try:
                result = boost.boost(db, app.client, app.settings(), amount=body.get("amount", 1),
                                     source=body.get("source") or self.headers.get("User-Agent", "")[:60],
                                     note=body.get("note"))
            except boost.NothingPlaying as error:
                return self._send(409, {"ok": False, "error": str(error)})
            log.info("boost +%d %s - %s (%s)", result["amount"], result["artist"], result["track"], result["context"])
            return self._send(200, result)

        def owntracks(self, db, body, _query):
            device = self.headers.get("X-Limit-D") or None
            messages = body if isinstance(body, list) else [body] if body else []
            for m in messages:
                if not isinstance(m, dict):
                    continue
                dev = device or m.get("tid") or (m.get("topic") or "").rsplit("/", 1)[-1] or "phone"
                if m.get("_type") == "location" and "lat" in m and "lon" in m:
                    store.add_location(
                        db, at=m["tst"] * 1000, device=dev, lat=m["lat"], lon=m["lon"],
                        acc_m=m.get("acc"), vel_kmh=m.get("vel"), batt=m.get("batt"), conn=m.get("conn"),
                        ssid=m.get("SSID"), bssid=m.get("BSSID"), trigger=m.get("t"),
                        inregions=m.get("inregions"), raw=m)
                elif m.get("_type") == "transition":
                    store.add_region_event(db, at=m["tst"] * 1000, device=dev, event=m.get("event"),
                                           region=m.get("desc"), raw=m)
            db.commit()
            return self._send(200, [])  # OwnTracks expects a JSON array

        def wifi(self, db, body, _query):
            store.add_wifi_event(db, at=_time(body.get("at")), device=body.get("device") or "phone",
                                 connected=_truthy(body.get("connected", True)), ssid=body.get("ssid") or None,
                                 bssid=body.get("bssid") or None, source=body.get("source"))
            db.commit()
            return self._send(200, {"ok": True})

        def activity(self, db, body, _query):
            machine = str(body["machine"]).strip()[:64]
            if not machine:
                raise ValueError("machine is empty")
            state = body.get("state") or ("active" if _truthy(body.get("active")) else "idle")
            if state not in ("active", "idle", "off"):
                raise ValueError(f"state must be active, idle or off, not {state!r}")
            store.machine_heartbeat(db, machine=machine, state=state, at=_time(body.get("at")),
                                    app=(body.get("app") or None), idle_s=body.get("idle_s"))
            db.commit()
            return self._send(200, {"ok": True})

        def context(self, db, _body, query):
            at = query.get("at", [None])[0]
            return self._send(200, classify.context_at(db, at, app.settings()))

        def status(self, db, _body, _query):
            one = lambda sql: (db.execute(sql).fetchone() or [None])[0]  # noqa: E731
            machines = {r["machine"]: {"state": r["state"], "last_seen": r["last_seen"]} for r in db.execute(
                "SELECT machine, state, MAX(last_seen) AS last_seen FROM machine_sessions GROUP BY machine")}
            return self._send(200, {
                "now": utc(),
                "last_location": one("SELECT MAX(at) FROM locations"),
                "last_wifi_event": one("SELECT MAX(at) FROM wifi_events"),
                "last_boost": one("SELECT MAX(boosted_at) FROM boosts"),
                "boosts": one("SELECT COUNT(*) FROM boosts"),
                "machines": machines,
                "spotify": app.client is not None,
            })

    return Handler


def _time(value):
    """None (now), epoch seconds, epoch ms, or an ISO string."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return value * 1000 if value < 1e11 else value
    return value


def _truthy(value):
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "connected")
    return bool(value)


def serve(app, host="127.0.0.1", port=DEFAULT_PORT):
    server = ThreadingHTTPServer((host, port), make_handler(app))
    server.daemon_threads = True
    log.info("context service on http://%s:%d", host, port)
    return server


def serve_in_background(app, host="127.0.0.1", port=DEFAULT_PORT):
    server = serve(app, host, port)
    threading.Thread(target=server.serve_forever, name="context-server", daemon=True).start()
    return server


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#161615">
<title>Boost</title>
<style>
  :root { --bg: #161615; --fg: #ececea; --muted: #9a9a94; --accent: #1db954; --bad: #e77; }
  * { box-sizing: border-box; }
  body { background: var(--bg); color: var(--fg); font: 17px/1.4 system-ui, sans-serif; margin: 0;
         min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center;
         padding: 24px; text-align: center; }
  button#boost { width: min(80vw, 340px); aspect-ratio: 1; border-radius: 50%; border: 0; background: var(--accent);
                 color: #0b0b0a; font: 700 2.4rem system-ui, sans-serif; touch-action: manipulation; }
  button#boost:active { transform: scale(.96); }
  button#boost[disabled] { opacity: .6; }
  #track { margin-top: 28px; font-size: 1.2rem; font-weight: 600; min-height: 1.4em; }
  #count, #msg { color: var(--muted); min-height: 1.4em; }
  #msg.bad { color: var(--bad); }
  #setup { margin-top: 32px; display: none; }
  #setup input { font: inherit; padding: 10px; width: min(80vw, 340px); border-radius: 8px; border: 1px solid #3a3a37;
                 background: #222; color: var(--fg); }
  a { color: var(--muted); font-size: .9rem; margin-top: 28px; }
</style></head>
<body>
  <button id="boost">+1</button>
  <div id="track"></div>
  <div id="count"></div>
  <div id="msg"></div>
  <form id="setup"><input id="token" placeholder="Token (RECOMMENDER_TOKEN)" autocomplete="off">
    <p><button type="submit">Save</button></p></form>
  <a href="#" id="change">token</a>
<script>
const $ = id => document.getElementById(id);
const params = new URLSearchParams(location.search);
if (params.get("token")) { localStorage.setItem("token", params.get("token")); history.replaceState(null, "", "/"); }
const token = () => localStorage.getItem("token") || "";
function showSetup(show) { $("setup").style.display = show ? "block" : "none"; }
if (!token()) showSetup(true);
$("change").onclick = e => { e.preventDefault(); $("token").value = token(); showSetup(true); };
$("setup").onsubmit = e => { e.preventDefault(); localStorage.setItem("token", $("token").value.trim()); showSetup(false); };
async function boost() {
  $("boost").disabled = true; $("msg").className = ""; $("msg").textContent = "";
  try {
    const r = await fetch("/api/boost", { method: "POST", headers: { "Authorization": "Bearer " + token(),
      "Content-Type": "application/json" }, body: JSON.stringify({ amount: 1, source: "page" }) });
    const j = await r.json();
    if (r.status === 401) { showSetup(true); throw new Error("Enter the token first."); }
    if (!j.ok) throw new Error(j.error);
    $("track").textContent = j.track + " \\u2014 " + j.artist;
    $("count").textContent = "+" + j.this_play + " this play \\u00b7 " + j.total + " all time \\u00b7 " + j.context;
    if (navigator.vibrate) navigator.vibrate(40);
  } catch (err) { $("msg").className = "bad"; $("msg").textContent = err.message; }
  finally { $("boost").disabled = false; }
}
$("boost").onclick = boost;
if (params.get("go") === "1") boost();
</script>
</body></html>
"""

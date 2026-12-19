"""HTTP API. Every endpoint except /api/health and /api/pair needs `Authorization: Bearer <device token>`.

  GET    /api/health                      {"ok": true}
  POST   /api/pair                        {"code", "name"} -> {"device", "token"} (the token is shown once)
  GET    /api/sync?since=<rev>            {"rev", "credential": {...}, "settings": {...}} changed after <rev>
  PUT    /api/<kind>/<name>               {"value", "base"}: set; 409 with "current" if it changed since <base>
  DELETE /api/<kind>/<name>?base=<rev>    remove (kept as a removal so other devices learn of it)

<kind> is `credential` (value: the key, a string) or `settings` (value: a JSON object, a job's plain
settings). `base` is the revision the device last saw of that item (0 = it had none); leave it out to
replace whatever is there, after the device's user chose to.
"""

import json
import logging
import re
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .store import MAX_VALUE, Conflict, KeysError, Unauthorized

log = logging.getLogger(__name__)

MAX_BODY = MAX_VALUE + 4096
ITEM = re.compile(r"/api/(credential|settings)/([^/]+)")


def _decode(kind, item):
    if kind == "settings" and item["value"] is not None:
        return {**item, "value": json.loads(item["value"])}
    return item


def make_server(store, host="127.0.0.1", port=8102):
    class Handler(BaseHTTPRequestHandler):
        server_version = "taskdeck-keys/0.1"

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def do_PUT(self):
            self._handle("PUT")

        def do_DELETE(self):
            self._handle("DELETE")

        def _handle(self, method):
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            path = url.path.rstrip("/") or "/"
            try:
                if method == "GET" and path == "/api/health":
                    return self._send(200, {"ok": True, "service": "taskdeck-keys"})
                if method == "POST" and path == "/api/pair":
                    body = self._body()
                    device, token = store.pair(body.get("code"), body.get("name"))
                    return self._send(200, {"device": device.id, "name": device.name, "token": token})
                header = self.headers.get("Authorization", "")
                device = store.device(header[7:] if header.startswith("Bearer ") else "")
                if method == "GET" and path == "/api/sync":
                    snap = store.snapshot(_int(query, "since"))
                    snap["settings"] = {k: _decode("settings", v) for k, v in snap["settings"].items()}
                    return self._send(200, snap)
                if match := ITEM.fullmatch(path):
                    kind, name = match[1], match[2]
                    if method == "PUT":
                        body = self._body()
                        value = body.get("value")
                        if kind == "settings":
                            if not isinstance(value, dict):
                                raise KeysError("Settings must be a JSON object.")
                            value = json.dumps(value, sort_keys=True)
                        base = body.get("base")
                        if base is not None and not isinstance(base, int):
                            raise KeysError("base must be a revision number.")
                        return self._send(200, _decode(kind, store.put(device, kind, name, value, base)))
                    if method == "DELETE":
                        base = _int(query, "base") if "base" in query else None
                        return self._send(200, store.put(device, kind, name, None, base))
                return self._send(404, {"error": f"no endpoint {method} {path}"})
            except Conflict as error:
                return self._send(409, {"error": str(error), "current": _decode(kind, error.current)})
            except Unauthorized as error:
                time.sleep(1)  # makes guessing slow
                return self._send(401, {"error": str(error)})
            except KeysError as error:
                return self._send(error.status, {"error": str(error)})
            except Exception:
                log.exception("%s %s failed", method, path)
                return self._send(500, {"error": "internal error; see the service's log"})

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise KeysError("Request too large.")
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                raise KeysError("Body must be JSON.") from None
            if not isinstance(body, dict):
                raise KeysError("Body must be a JSON object.")
            return body

        def _send(self, status, data):
            payload = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, fmt, *args):  # the request line only: never bodies, never headers
            log.info("%s %s", self.address_string(), fmt % args)

    return ThreadingHTTPServer((host, port), Handler)


def _int(query, name):
    try:
        return max(0, int(query.get(name, ["0"])[0]))
    except ValueError:
        raise KeysError(f"{name} must be a number.") from None

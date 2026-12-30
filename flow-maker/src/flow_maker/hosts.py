"""Settings and the small HTTP clients for the hosts Flow Maker talks to. Standard library only."""

from __future__ import annotations

import base64
import http.client
import json
import os
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[2] / "flow-maker.toml"


class HostError(RuntimeError):
    """A host refused or couldn't be reached; the message says which and why."""


class Unreachable(HostError):
    """No proper answer: the network, or the service behind its proxy, is down. It may well come back."""


def load_config(path: str | os.PathLike | None = None) -> dict:
    p = Path(path or os.environ.get("FLOW_MAKER_CONFIG") or CONFIG)
    with open(p, "rb") as f:
        return tomllib.load(f)


def read_token(host: dict) -> str | None:
    tf = host.get("token_file")
    if not tf:
        return None
    try:
        return Path(tf).expanduser().read_text().strip()
    except FileNotFoundError:
        raise HostError(f"no token for {host.get('title', host['url'])}: {tf} is missing")


class Http:
    def __init__(self, name: str, url: str, token: str | None = None, timeout: float = 30):
        self.name, self.url, self.token, self.timeout = name, url.rstrip("/"), token, timeout

    def request(self, method: str, path: str, body: bytes | None = None, ctype: str | None = None,
                timeout: float | None = None) -> tuple[int, bytes]:
        headers = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if ctype:
            headers["Content-Type"] = ctype
        req = urllib.request.Request(self.url + path, data=body, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            with e:
                return e.code, e.read()
        except (OSError, http.client.HTTPException) as e:  # a cut-off answer is an HTTPException
            reason = getattr(e, "reason", e)
            raise Unreachable(f"{self.name}: can't reach {self.url} ({reason})") from e

    def json(self, method: str, path: str, payload=None, timeout: float | None = None):
        body = json.dumps(payload).encode() if payload is not None else None
        status, data = self.request(method, path, body, "application/json" if body else None, timeout)
        try:
            out = json.loads(data or b"null")
        except ValueError:
            kind = Unreachable if status in (502, 503, 504) else HostError
            raise kind(f"{self.name}: HTTP {status}, not JSON: {data[:200]!r}")
        if status == 401:
            raise HostError(f"{self.name}: the token was refused (HTTP 401)")
        return status, out


class Chromers(Http):
    """Chromers Odyssey's daemon: flows, their runs, and the files a run delivered.

    The browser carries on when the connection to it drops, so watching a run and fetching its files wait up to
    LOST_FOR seconds for it to come back. Starting a flow is never repeated: it may have started all the same."""

    LOST_FOR = 10 * 60
    RETRY_EVERY = 5
    on_lost = staticmethod(lambda message: None)  # hears when the connection is lost, and when it's back

    def patiently(self, ask):
        """ask(), again and again while the host can't be reached."""
        lost = None
        while True:
            try:
                answer = ask()
            except Unreachable as e:
                now = time.monotonic()
                if lost is None:
                    lost = now
                    self.on_lost(f"lost the connection, trying again for {self.LOST_FOR / 60:.0f} minutes: {e}")
                if now - lost >= self.LOST_FOR:
                    raise HostError(f"{e}, for {self.LOST_FOR / 60:.0f} minutes") from e
                time.sleep(self.RETRY_EVERY)
            else:
                if lost is not None:
                    self.on_lost(f"connected again after {time.monotonic() - lost:.0f}s")
                return answer

    def call(self, command: str, timeout: float | None = None, **args):
        status, out = self.json("POST", f"/api/commands/{command}", {k: v for k, v in args.items() if v is not None},
                                timeout)
        if not (isinstance(out, dict) and out.get("ok")):
            err = out.get("error") if isinstance(out, dict) else out
            raise HostError(f"{self.name}: {command}: {err}")
        return out["result"]

    def flows(self) -> list[dict]:
        return self.call("flow.list")

    def start(self, flow: str, only: list[str] | None = None) -> str:
        return self.call("flow.start", name=flow, only=only)["id"]

    def run(self, run_id: str) -> dict:
        return self.call("run.get", id=run_id)

    def wait(self, run_id: str, timeout: float = 25 * 60, every: float = 5, on_change=None,
             on_poll=None) -> dict:
        """Until the run ends. ``on_change`` hears of each new status, ``on_poll`` of every answer."""
        end, last = time.monotonic() + timeout, None
        while True:
            r = self.patiently(lambda: self.run(run_id))
            if on_change and r["status"] != last:
                on_change(r)
            last = r["status"]
            if on_poll:
                on_poll(r)
            if r["status"] not in ("starting", "running"):
                return r
            if time.monotonic() > end:
                raise HostError(f"{self.name}: run {run_id} still {r['status']} after {timeout / 60:.0f} minutes")
            time.sleep(every)

    def fetch(self, path: str) -> bytes:
        status, data = self.patiently(lambda: self.request("GET", path, timeout=120))
        if status != 200:
            raise HostError(f"{self.name}: GET {path}: HTTP {status} {data[:200]!r}")
        return data


class Budget(Http):
    """The budget service: a batch of exports stored all together, or none."""

    def upload(self, files: list[tuple[str, str, bytes]], dry_run: bool = False) -> tuple[bool, list[dict]]:
        payload = {"files": [{"name": n, "account": a, "data": base64.b64encode(d).decode()} for n, a, d in files],
                   "dry_run": dry_run}
        status, out = self.json("POST", "/api/upload", payload, timeout=120)
        if status not in (200, 409) or not isinstance(out, dict) or "results" not in out:
            msg = out.get("message") if isinstance(out, dict) else out
            raise HostError(f"{self.name}: upload refused (HTTP {status}): {msg}")
        return bool(out["ok"]), out["results"]


    PENDING_WAITS = (0, 5, 20, 60)  # seconds before each try

    def pending(self, accounts: list[dict], waits=None) -> dict:
        """POST /api/pending: each account's pending rows, replacing what was there -> {account: rows stored}.
        Retried on a 5xx or a dropped connection (it replaces, so a repeat is safe); a 400 is final."""
        body = json.dumps({"accounts": accounts}).encode()
        last = ""
        for wait in self.PENDING_WAITS if waits is None else waits:
            time.sleep(wait)
            try:
                status, data = self.request("POST", "/api/pending", body, "application/json", timeout=60)
            except HostError as e:
                last = str(e)
                continue
            try:
                out = json.loads(data or b"null")
            except ValueError:
                out = None
            msg = out.get("message") if isinstance(out, dict) else data[:200].decode(errors="replace")
            if status == 200 and isinstance(out, dict) and out.get("ok"):
                return out.get("stored") or {}
            last = f"{self.name}: pending rows refused (HTTP {status}): {msg}"
            if status < 500:
                raise HostError(last)
        raise HostError(last + " (gave up after several tries)")


class HomeRunner(Http):
    def jobs(self) -> list[dict]:
        status, out = self.json("GET", "/jobs")
        if status != 200:
            raise HostError(f"{self.name}: /jobs: HTTP {status}")
        return out if isinstance(out, list) else out.get("jobs", [])


def client(name: str, host: dict):
    cls = {"chromers": Chromers, "budget": Budget, "home-runner": HomeRunner}[host["kind"]]
    return cls(name, host["url"], read_token(host))


def quote(s: str) -> str:
    return urllib.parse.quote(s, safe="")

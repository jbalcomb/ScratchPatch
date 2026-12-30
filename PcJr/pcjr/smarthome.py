"""Separate smart-home inventory & health connector (Google Home, smart plugs, bridges).

Smart-home devices cannot run OS agents, so PcJr tracks them via reachability
probes (TCP / HTTP / manual inventory) with explicit timeouts and retries.
"""

from __future__ import annotations

import http.client
import socket
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from pcjr.config import load_fwv, load_tsv
from pcjr.store import utc_now_iso


def load_smarthome_devices(config_dir: Path) -> list[dict[str, str]]:
    fwv_path = config_dir / "smarthome" / "devices.fwv"
    if fwv_path.is_file():
        return load_fwv(fwv_path)
    return load_tsv(config_dir / "smarthome" / "devices.tsv")


def _tcp_probe(host: str, port: int, timeout: float) -> tuple[bool, int | None, str]:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, None, "tcp reachable"
    except (TimeoutError, socket.timeout, OSError) as exc:
        return False, None, f"{type(exc).__name__}: {exc}"


def _http_probe(
    host: str,
    port: int,
    timeout: float,
    opener: Callable[..., object] = urllib.request.urlopen,
) -> tuple[bool, int | None, bool, str]:
    scheme = "https" if port == 443 else "http"
    url = f"{scheme}://{host}:{port}/"
    req = urllib.request.Request(url, method="GET")
    try:
        with opener(req, timeout=timeout) as resp:  # type: ignore[attr-defined]
            code = int(getattr(resp, "status", 200))
            resp.read(1024)
            if 200 <= code < 400:
                return True, code, False, f"HTTP {code}"
            return False, code, code >= 500, f"HTTP {code}"
    except urllib.error.HTTPError as exc:
        code = int(exc.code)
        return False, code, code >= 500, f"HTTP {code}: {exc.reason}"
    except (
        urllib.error.URLError,
        TimeoutError,
        socket.timeout,
        http.client.IncompleteRead,
        http.client.HTTPException,
        ConnectionError,
        OSError,
    ) as exc:
        return False, None, True, f"{type(exc).__name__}: {exc}"


def probe_device(
    device: dict[str, str],
    timeout: float = 3.0,
    retries: int = 2,
    backoff: float = 0.5,
    tcp_fn: Callable[[str, int, float], tuple[bool, int | None, str]] = _tcp_probe,
    http_opener: Callable[..., object] = urllib.request.urlopen,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    dev_id = device.get("id", "")
    name = device.get("name", "")
    kind = device.get("kind", "")
    room = device.get("room", "")
    host = device.get("host_or_ip", "").strip()
    probe_mode = (device.get("probe") or "manual").strip().lower()
    raw_port = (device.get("port") or "").strip()

    if probe_mode == "manual" or not host:
        return {
            "id": dev_id,
            "name": name,
            "kind": kind,
            "room": room,
            "host_or_ip": host,
            "probe": probe_mode,
            "status": "manual",
            "attempts": 0,
            "detail": device.get("notes", "inventory only"),
            "checked_at": utc_now_iso(),
        }

    default_port = 80 if probe_mode == "http" else 8009
    try:
        port = int(raw_port) if raw_port else default_port
    except ValueError:
        return {
            "id": dev_id,
            "name": name,
            "kind": kind,
            "room": room,
            "host_or_ip": host,
            "probe": probe_mode,
            "status": "error",
            "attempts": 0,
            "detail": f"invalid port: {raw_port!r}",
            "checked_at": utc_now_iso(),
        }

    attempts = 0
    last_detail = ""
    for attempt in range(max(0, retries) + 1):
        attempts = attempt + 1
        if probe_mode == "tcp":
            ok, _, detail = tcp_fn(host, port, timeout)
            retryable = not ok
        elif probe_mode == "http":
            ok, _, retryable, detail = _http_probe(host, port, timeout, opener=http_opener)
        else:
            return {
                "id": dev_id,
                "name": name,
                "kind": kind,
                "room": room,
                "host_or_ip": host,
                "probe": probe_mode,
                "status": "error",
                "attempts": 0,
                "detail": f"unsupported probe mode: {probe_mode!r}",
                "checked_at": utc_now_iso(),
            }
        last_detail = detail
        if ok:
            return {
                "id": dev_id,
                "name": name,
                "kind": kind,
                "room": room,
                "host_or_ip": f"{host}:{port}",
                "probe": probe_mode,
                "status": "online",
                "attempts": attempts,
                "detail": detail,
                "checked_at": utc_now_iso(),
            }
        if not retryable or attempt >= retries:
            break
        sleeper(backoff * (2 ** attempt))

    return {
        "id": dev_id,
        "name": name,
        "kind": kind,
        "room": room,
        "host_or_ip": f"{host}:{port}",
        "probe": probe_mode,
        "status": "offline",
        "attempts": attempts,
        "detail": last_detail,
        "checked_at": utc_now_iso(),
    }


def check_all_devices(
    devices: list[dict[str, str]],
    timeout: float = 3.0,
    retries: int = 2,
    tcp_fn: Callable[[str, int, float], tuple[bool, int | None, str]] = _tcp_probe,
    http_opener: Callable[..., object] = urllib.request.urlopen,
    sleeper: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    results = [
        probe_device(
            dev,
            timeout=timeout,
            retries=retries,
            tcp_fn=tcp_fn,
            http_opener=http_opener,
            sleeper=sleeper,
        )
        for dev in devices
    ]
    return {
        "area": "smarthome",
        "captured_at": utc_now_iso(),
        "status": "ok",
        "devices": results,
    }

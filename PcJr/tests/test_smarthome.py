from __future__ import annotations

import http.client
import io
import unittest
import urllib.error

from pcjr.smarthome import check_all_devices, probe_device


class _FakeResp:
    def __init__(self, status: int = 200) -> None:
        self.status = status

    def read(self, n: int = -1) -> bytes:
        return b"ok"

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *args: object) -> None:
        return None


class TestSmartHome(unittest.TestCase):
    def test_manual_inventory_only(self) -> None:
        res = probe_device({"id": "gh-kitchen", "name": "Kitchen Mini", "kind": "google-home", "room": "Kitchen", "probe": "manual"})
        self.assertEqual(res["status"], "manual")
        self.assertEqual(res["attempts"], 0)

    def test_tcp_retries_then_recovers(self) -> None:
        calls = 0

        def fake_tcp(host: str, port: int, timeout: float):
            nonlocal calls
            calls += 1
            if calls < 2:
                return False, None, "TimeoutError: timed out"
            return True, None, "tcp reachable"

        res = probe_device(
            {"id": "gh-office", "name": "Office Hub", "kind": "google-home", "host_or_ip": "192.168.1.50", "port": "8009", "probe": "tcp"},
            retries=2,
            tcp_fn=fake_tcp,
            sleeper=lambda _: None,
        )
        self.assertEqual(res["status"], "online")
        self.assertEqual(res["attempts"], 2)

    def test_http_5xx_and_incomplete_read_mark_offline(self) -> None:
        calls = 0

        def fake_http(req, timeout=3.0):
            nonlocal calls
            calls += 1
            if calls == 1:
                raise urllib.error.HTTPError(req.full_url, 503, "Unavailable", {}, io.BytesIO(b""))
            raise http.client.IncompleteRead(b"part", 10)

        snap = check_all_devices(
            [{"id": "plug-desk", "name": "Desk Plug", "kind": "smart-plug", "host_or_ip": "192.168.1.60", "port": "80", "probe": "http"}],
            retries=1,
            http_opener=fake_http,
            sleeper=lambda _: None,
        )
        dev = snap["devices"][0]
        self.assertEqual(dev["status"], "offline")
        self.assertEqual(dev["attempts"], 2)

    def test_invalid_port_reported_cleanly(self) -> None:
        res = probe_device({"id": "bad", "host_or_ip": "192.168.1.61", "port": "abc", "probe": "tcp"})
        self.assertEqual(res["status"], "error")


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import http.client
import io
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path

from pcjr.alerts import NtfyClient
from pcjr.config import Secrets, load_config
from pcjr.store import PcJrStore


class _FakeResp:
    def __init__(self, status: int = 200, body: bytes = b"ok", read_exc: Exception | None = None) -> None:
        self.status = status
        self._body = body
        self._read_exc = read_exc

    def read(self) -> bytes:
        if self._read_exc is not None:
            raise self._read_exc
        return self._body

    def __enter__(self) -> "_FakeResp":
        return self

    def __exit__(self, *args: object) -> None:
        return None


class TestStoreAndAlerts(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "pcjr.sqlite3"
        self.store = PcJrStore(self.db_path)
        self.cfg = load_config(os_name="windows", hostname="test-host")
        self.secrets = Secrets(ntfy_url="http://imustai:8080", ntfy_topic="pcjr-test", ntfy_token="tok")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_concurrent_sqlite_writers(self) -> None:
        errors: list[Exception] = []

        def worker(idx: int) -> None:
            try:
                store = PcJrStore(self.db_path)
                for n in range(10):
                    store.save_snapshot("perf", "test-host", "ok", {"worker": idx, "n": n})
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])

    def test_retries_5xx_then_succeeds(self) -> None:
        calls = 0
        sleeps: list[float] = []

        def fake_open(req, timeout=10.0):
            nonlocal calls
            calls += 1
            if calls < 3:
                raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", {}, io.BytesIO(b""))
            return _FakeResp(200)

        client = NtfyClient(self.secrets, self.store, self.cfg, opener=fake_open, sleeper=sleeps.append)
        res = client.send("warn", "Drift detected", "Edge PDF policy unset")
        self.assertTrue(res.delivered)
        self.assertFalse(res.queued)
        self.assertEqual(res.attempts, 3)
        self.assertEqual(len(sleeps), 2)
        self.assertEqual(self.store.queue_count(), 0)

    def test_timeout_and_incomplete_read_queue_then_flush(self) -> None:
        def failing_open(req, timeout=10.0):
            if req.method == "POST":
                raise http.client.IncompleteRead(b"partial", 10)
            raise TimeoutError("timed out")

        sleeps: list[float] = []
        client = NtfyClient(self.secrets, self.store, self.cfg, opener=failing_open, sleeper=sleeps.append)
        res = client.send("urgent", "Reboot pending", "Pending CBS reboot")
        self.assertFalse(res.delivered)
        self.assertTrue(res.queued)
        self.assertEqual(self.store.queue_count(), 1)

        # Now recover and flush queue
        recovered = NtfyClient(
            self.secrets,
            self.store,
            self.cfg,
            opener=lambda req, timeout=10.0: _FakeResp(200),
            sleeper=sleeps.append,
        )
        stats = recovered.flush_queue()
        self.assertEqual(stats, {"sent": 1, "failed": 0, "remaining": 0})

    def test_cooldown_deduplicates_alerts(self) -> None:
        calls = 0

        def fake_open(req, timeout=10.0):
            nonlocal calls
            calls += 1
            return _FakeResp(200)

        client = NtfyClient(self.secrets, self.store, self.cfg, opener=fake_open, sleeper=lambda _: None)
        first = client.send("warn", "Same", "Body")
        second = client.send("warn", "Same", "Body")
        self.assertTrue(first.delivered)
        self.assertTrue(second.skipped)
        self.assertEqual(calls, 1)


if __name__ == "__main__":
    unittest.main()

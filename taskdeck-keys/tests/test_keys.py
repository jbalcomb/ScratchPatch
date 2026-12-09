import json
import stat
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from keys_service import server as server_module
from keys_service import store as store_module
from keys_service.server import make_server
from keys_service.store import Conflict, Device, KeysError, Store, Unauthorized

PHONE = Device("p1", "Phone")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()) / "keys"
        self.store = Store(self.dir)

    def test_files_are_private(self):
        self.assertEqual(stat.S_IMODE(self.dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.dir / "keys.sqlite3").stat().st_mode), 0o600)

    def test_set_and_change_with_base(self):
        first = self.store.put(PHONE, "credential", "gemini_api_key", "AIza1", 0)
        second = self.store.put(PHONE, "credential", "gemini_api_key", "AIza2", first["rev"])
        self.assertGreater(second["rev"], first["rev"])
        self.assertEqual(self.store.items("credential")["gemini_api_key"]["value"], "AIza2")

    def test_stale_base_is_a_conflict(self):
        self.store.put(PHONE, "credential", "gemini_api_key", "AIza1", 0)
        with self.assertRaises(Conflict) as caught:
            self.store.put(Device("d1", "Desktop"), "credential", "gemini_api_key", "AIzaOther", 0)
        self.assertEqual(caught.exception.current["value"], "AIza1")
        self.assertEqual(self.store.items("credential")["gemini_api_key"]["value"], "AIza1")

    def test_no_base_replaces(self):
        self.store.put(PHONE, "credential", "gemini_api_key", "AIza1", 0)
        self.store.put(PHONE, "credential", "gemini_api_key", "AIza2", None)
        self.assertEqual(self.store.items("credential")["gemini_api_key"]["value"], "AIza2")

    def test_same_value_is_not_a_conflict(self):
        rev = self.store.put(PHONE, "credential", "gemini_api_key", "AIza1", 0)["rev"]
        again = self.store.put(Device("d1", "Desktop"), "credential", "gemini_api_key", "AIza1", 0)
        self.assertEqual(again["rev"], rev)

    def test_blank_is_refused_and_removal_is_kept(self):
        with self.assertRaises(KeysError):
            self.store.put(PHONE, "credential", "gemini_api_key", "  ", 0)
        rev = self.store.put(PHONE, "credential", "gemini_api_key", "AIza1", 0)["rev"]
        self.store.put(PHONE, "credential", "gemini_api_key", None, rev)
        changed = self.store.snapshot(rev)["credential"]
        self.assertIsNone(changed["gemini_api_key"]["value"])

    def test_since_returns_only_changes(self):
        self.store.put(PHONE, "credential", "a_key", "one", 0)
        rev = self.store.snapshot()["rev"]
        self.store.put(PHONE, "settings", "budget", '{"url": "x"}', 0)
        snap = self.store.snapshot(rev)
        self.assertEqual(snap["credential"], {})
        self.assertEqual(list(snap["settings"]), ["budget"])

    def test_bad_names(self):
        for kind, name in (("credential", "Bad Name"), ("credential", "../x"), ("other", "ok")):
            with self.assertRaises(KeysError):
                self.store.put(PHONE, kind, name, "v", None)

    def test_pairing_code_works_once(self):
        code = self.store.new_code()
        device, token = self.store.pair(code[:4] + "-" + code[4:].lower(), "Pixel")
        self.assertEqual(self.store.device(token).id, device.id)
        with self.assertRaises(Unauthorized):
            self.store.pair(code, "Again")

    def test_token_hash_only(self):
        _, token = self.store.pair(self.store.new_code(), "Pixel")
        raw = (self.dir / "keys.sqlite3").read_bytes()
        self.assertNotIn(token.encode(), raw)

    def test_expired_code(self):
        code = self.store.new_code()
        later = store_module.time.time() + store_module.CODE_MINUTES * 60 + 1
        with mock.patch.object(store_module.time, "time", return_value=later), self.assertRaises(Unauthorized):
            self.store.pair(code, "Pixel")

    def test_guessing_cancels_codes(self):
        code = self.store.new_code()
        for _ in range(store_module.MAX_CODE_TRIES):
            with self.assertRaises(Unauthorized):
                self.store.pair("WRONGXYZ", "Guess")
        with self.assertRaises(Unauthorized):
            self.store.pair(code, "Pixel")

    def test_revoke(self):
        device, token = self.store.pair(self.store.new_code(), "Pixel")
        self.store.revoke(device.id)
        with self.assertRaises(Unauthorized):
            self.store.device(token)

    def test_history_has_no_values(self):
        self.store.put(PHONE, "credential", "gemini_api_key", "AIzaSECRET", 0)
        self.assertNotIn("AIzaSECRET", json.dumps(self.store.history()))


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(Path(tempfile.mkdtemp()))
        self.server = make_server(self.store, "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.sleep = mock.patch.object(server_module.time, "sleep").start()
        self.addCleanup(mock.patch.stopall)

    def call(self, method, path, body=None, token=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method)
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    def pair(self):
        status, body = self.call("POST", "/api/pair", {"code": self.store.new_code(), "name": "Pixel"})
        self.assertEqual(status, 200)
        return body["token"]

    def test_health_needs_no_token(self):
        self.assertEqual(self.call("GET", "/api/health")[0], 200)

    def test_needs_a_token(self):
        status, _ = self.call("GET", "/api/sync")
        self.assertEqual(status, 401)
        self.assertEqual(self.call("GET", "/api/sync", token="nope")[0], 401)
        self.sleep.assert_called_with(1)

    def test_round_trip(self):
        token = self.pair()
        status, item = self.call("PUT", "/api/credential/gemini_api_key", {"value": "AIza1", "base": 0}, token)
        self.assertEqual(status, 200)
        self.call("PUT", "/api/settings/daily_log", {"value": {"sheet_id": "abc"}, "base": 0}, token)
        status, snap = self.call("GET", "/api/sync", token=token)
        self.assertEqual(snap["credential"]["gemini_api_key"]["value"], "AIza1")
        self.assertEqual(snap["settings"]["daily_log"]["value"], {"sheet_id": "abc"})
        status, conflict = self.call("PUT", "/api/credential/gemini_api_key", {"value": "AIza2", "base": 0}, token)
        self.assertEqual((status, conflict["current"]["value"]), (409, "AIza1"))
        status, _ = self.call("DELETE", f"/api/credential/gemini_api_key?base={item['rev']}", token=token)
        self.assertEqual(status, 200)
        status, snap = self.call("GET", f"/api/sync?since={item['rev']}", token=token)
        self.assertIsNone(snap["credential"]["gemini_api_key"]["value"])

    def test_settings_must_be_an_object(self):
        token = self.pair()
        self.assertEqual(self.call("PUT", "/api/settings/x", {"value": "str"}, token)[0], 400)

    def test_unknown_kind(self):
        token = self.pair()
        self.assertEqual(self.call("PUT", "/api/other/x", {"value": "v"}, token)[0], 404)


if __name__ == "__main__":
    unittest.main()

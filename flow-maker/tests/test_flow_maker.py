"""Flow Maker against fake Chromers and budget services (no browser, no bank)."""

import base64
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from flow_maker import catalog, pipelines, runs
from flow_maker.pipelines import account_of

TOKEN = "t0ken"
ACCOUNTS = {"BofA CH Daily": "checking", "BofA CH Bills": "bills", "BofA SV2": "savings"}
FILES = {"2026-12-17-BofA-CH-Daily-2.csv": b"daily", "2026-12-17-BofA-CH-Bills.csv": b"bills",
         "2026-12-17-BofA-SV2.csv": b"save"}


class Fake:
    """One fake host: Chromers (flows, runs, files) and the budget service's /api/upload."""

    def __init__(self):
        self.flow_status = "done"
        self.budget_ok = True
        self.uploads = []
        self.polls = 0
        self.stopped = False
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, obj, raw=None):
                data = raw if raw is not None else json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def authed(self):
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    self.send(401, {"ok": False, "error": "missing or invalid token"})
                    return False
                return True

            def do_GET(self):
                if not self.authed():
                    return
                prefix = "/api/runs/run-1/files/"
                if self.path.startswith(prefix):
                    return self.send(200, None, FILES[self.path[len(prefix):]])
                self.send(404, {"ok": False})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/upload":
                    fake.uploads.append(body)
                    results = [{"name": f["name"], "account": f["account"],
                                "status": ("ok" if body.get("dry_run") else "stored") if fake.budget_ok else "error",
                                "message": "stored as #1" if fake.budget_ok else "doesn't carry on from the balance",
                                "rows": 3, "new": 2} for f in body["files"]]
                    return self.send(200 if fake.budget_ok else 409, {"ok": fake.budget_ok, "results": results})
                if not self.authed():
                    return
                cmd = self.path.rsplit("/", 1)[1]
                if cmd == "flow.list":
                    r = [{"name": "bofa-transactions", "description": "BofA", "delivers": "3 CSVs",
                          "choices": list(ACCOUNTS)}]
                elif cmd == "flow.start":
                    r = {"id": "run-1"}
                elif cmd == "flow.stop":
                    fake.stopped = True
                    r = {"stopping": True}
                elif cmd == "run.get":
                    fake.polls += 1
                    status = "running" if fake.polls < 2 else fake.flow_status
                    r = {"id": "run-1", "flow": "bofa-transactions", "status": status, "seconds": 9,
                         "error": "couldn't find Download" if status == "failed" else None,
                         "screenshot": "/api/runs/run-1/screenshot" if status == "failed" else None,
                         "files": [{"name": n, "bytes": len(d), "download": f"/api/runs/run-1/files/{n}"}
                                   for n, d in FILES.items()] if status == "done" else []}
                else:
                    return self.send(400, {"ok": False, "error": f"unknown {cmd}"})
                self.send(200, {"ok": True, "result": r})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


class FlowMakerTest(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.tmp = tempfile.TemporaryDirectory()
        tok = Path(self.tmp.name) / "token"
        tok.write_text(TOKEN)
        runs.HOME = Path(self.tmp.name) / "home"
        self.cfg = {
            "hosts": {"chromers": {"kind": "chromers", "url": self.fake.url, "token_file": str(tok)},
                      "budget": {"kind": "budget", "url": self.fake.url},
                      "home-runner": {"kind": "home-runner", "url": "http://127.0.0.1:9", "token_file": str(tok)}},
            "pipelines": {"bofa-to-budget": {"flow": "bofa-transactions", "accounts": ACCOUNTS,
                                             "title": "BofA into budget"}},
        }

    def tearDown(self):
        self.fake.server.shutdown()
        self.tmp.cleanup()

    def run_it(self, **kw):
        return pipelines.run_pipeline(self.cfg, "bofa-to-budget", echo=lambda *_: None, poll=0.01, **kw)

    def test_account_of(self):
        self.assertEqual(account_of("2026-12-17-BofA-CH-Daily-2.csv", ACCOUNTS), "checking")
        self.assertEqual(account_of("2026-12-17-BofA-SV2.csv", ACCOUNTS), "savings")
        self.assertIsNone(account_of("statement.csv", ACCOUNTS))

    def test_runs_flow_fetches_and_uploads_one_batch(self):
        r = self.run_it()
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(self.fake.uploads), 1)
        sent = {f["account"]: base64.b64decode(f["data"]) for f in self.fake.uploads[0]["files"]}
        self.assertEqual(sent, {"checking": b"daily", "bills": b"bills", "savings": b"save"})
        self.assertEqual(set(r["result"]["accounts"]), {"checking", "bills", "savings"})
        kept = sorted(p.name for p in (runs.HOME / "runs" / r["id"]).iterdir())
        self.assertEqual(kept, sorted([*FILES, "run.json"]))
        self.assertEqual(runs.history("bofa-to-budget")[0]["status"], "done")

    def test_dry_run_is_passed_on(self):
        r = self.run_it(dry_run=True)
        self.assertTrue(r["ok"])
        self.assertTrue(self.fake.uploads[0]["dry_run"])

    def test_failed_flow_stops_before_budget(self):
        self.fake.flow_status = "failed"
        r = self.run_it()
        self.assertFalse(r["ok"])
        self.assertIn("couldn't find Download", r["error"])
        self.assertIn("/screenshot", r["error"])
        self.assertEqual(self.fake.uploads, [])

    def test_budget_refusal_is_reported(self):
        self.fake.budget_ok = False
        r = self.run_it()
        self.assertFalse(r["ok"])
        self.assertIn("stored nothing", r["error"])
        self.assertIn("balance", r["error"])

    def test_unknown_file_name_stops(self):
        cfg = dict(self.cfg, pipelines={"bofa-to-budget": {**self.cfg["pipelines"]["bofa-to-budget"],
                                                           "accounts": {"BofA CH Daily": "checking"}}})
        r = pipelines.run_pipeline(cfg, "bofa-to-budget", echo=lambda *_: None, poll=0.01)
        self.assertFalse(r["ok"])
        self.assertIn("flow-maker.toml", r["error"])
        self.assertEqual(self.fake.uploads, [])

    def test_bad_token_is_said_plainly(self):
        Path(self.cfg["hosts"]["chromers"]["token_file"]).write_text("wrong")
        r = self.run_it()
        self.assertFalse(r["ok"])
        self.assertIn("token was refused", r["error"])

    def test_catalog_lists_pipelines_flows_and_unreachable_hosts(self):
        items = {(i["kind"], i["name"]): i for i in catalog.catalog(self.cfg)}
        self.assertIn(("pipeline", "bofa-to-budget"), items)
        self.assertEqual(items[("flow", "bofa-transactions")]["delivers"], "3 CSVs")
        self.assertIn("can't reach", items[("host", "home-runner")]["error"])


if __name__ == "__main__":
    unittest.main()

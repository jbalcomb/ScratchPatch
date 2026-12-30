"""Flow Maker against fake Chromers and budget services (no browser, no bank)."""

import _thread
import base64
import contextlib
import io
import json
import os
import signal
import tempfile
import threading
import unittest
import urllib.parse
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from flow_maker import __main__ as cli, catalog, hosts, pipelines, runs
from flow_maker.pipelines import account_of

TOKEN = "t0ken"
ACCOUNTS = {"BofA CH Daily": "checking", "BofA CH Bills": "bills", "BofA SV2": "savings"}
FILES = {"2026-12-17-BofA-CH-Daily-2.csv": b"daily", "2026-12-17-BofA-CH-Bills.csv": b"bills",
         "2026-12-17-BofA-SV2.csv": b"save"}


EMPTY = (b"The time period you have requested to download has no posted transactions.\n"
         b"Please select a new date range.\n")


def bofa(*txns):
    """A Bank of America export: (MM/DD/YYYY, amount, running balance) per transaction, oldest first."""
    lines = ["Description,,Summary Amt.", "Beginning balance as of x,,", "", "Date,Description,Amount,Running Bal."]
    lines += [f'{d},"Payment {i}","{a:.2f}","{b:.2f}"' for i, (d, a, b) in enumerate(txns)]
    return ("\n".join(lines) + "\n").encode()


class Ledger:
    """The budget service's rules, enough for these tests: an empty period is "empty"; a file with transactions
    fits when nothing is stored yet, it shares a transaction with what is, or it starts from the last stored
    balance. Only real (not dry) uploads store."""

    def __init__(self, stored=None):
        self.stored = {a: list(r) for a, r in (stored or {}).items()}

    def judge(self, f, dry_run):
        rows = pipelines.bofa_rows(base64.b64decode(f["data"]))
        if not rows:
            return "empty", "no transactions in this file"
        have = self.stored.get(f["account"], [])
        if have and not pipelines.follows_on(have, rows):
            return "error", f"doesn't look like {f['account']}: it starts from somewhere else. days missing?"
        if dry_run:
            return "ok", f"{len(rows)} rows would be stored"
        new = [r for r in rows if r not in have]
        self.stored[f["account"]] = have + new
        return "stored", f"{len(rows)} rows, {len(new)} new"


class Fake:
    """One fake host: Chromers (flows, runs, files) and the budget service's /api/upload."""

    def __init__(self):
        self.flow_status = "done"
        self.refuse = set()  # accounts the budget service refuses
        self.files = dict(FILES)  # what the flow run delivered
        self.ledger = None  # a Ledger: judge files by content instead of by `refuse`
        self.uploads = []
        self.pending_files = None  # what bofa-processing delivers (None: that flow isn't started in the test)
        self.pending_status = "done"
        self.pending_answers = []  # HTTP statuses /api/pending gives, in turn; then 200
        self.pending_posts = []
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
                for rid, files in (("run-1", fake.files), ("run-2", fake.pending_files or {})):
                    prefix = f"/api/runs/{rid}/files/"
                    if self.path.startswith(prefix):
                        return self.send(200, None, files[urllib.parse.unquote(self.path[len(prefix):])])
                self.send(404, {"ok": False})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/api/pending":
                    fake.pending_posts.append(body)
                    code = fake.pending_answers.pop(0) if fake.pending_answers else 200
                    if code == 200:
                        return self.send(200, {"ok": True, "stored": {a["account"]: len(a["rows"]) for a in body["accounts"]}})
                    return self.send(code, {"message": "nothing stored: bills row 1: needs a description"})
                if self.path == "/api/upload":
                    fake.uploads.append(body)
                    results = [{"name": f["name"], "account": f["account"],
                                "status": "error" if f["account"] in fake.refuse else
                                          ("ok" if body.get("dry_run") else "stored"),
                                "message": "doesn't carry on from the balance" if f["account"] in fake.refuse
                                           else "stored as #1",
                                "rows": 3, "new": 2} for f in body["files"]]
                    if fake.ledger:
                        for r, f in zip(results, body["files"]):
                            r["status"], r["message"] = fake.ledger.judge(f, body.get("dry_run"))
                            r["rows"] = len(pipelines.bofa_rows(base64.b64decode(f["data"])))
                    ok = all(r["status"] != "error" for r in results)
                    return self.send(200 if ok else 409, {"ok": ok, "results": results})
                if not self.authed():
                    return
                cmd = self.path.rsplit("/", 1)[1]
                if cmd == "flow.list":
                    r = [{"name": "bofa-transactions", "description": "BofA", "delivers": "3 CSVs",
                          "choices": list(ACCOUNTS)}]
                elif cmd == "flow.start":
                    r = {"id": "run-2" if body["name"] == "bofa-processing" else "run-1"}
                elif cmd == "flow.stop":
                    fake.stopped = True
                    r = {"stopping": True}
                elif cmd == "run.get" and body["id"] == "run-2":
                    st = fake.pending_status
                    r = {"id": "run-2", "flow": "bofa-processing", "status": st, "seconds": 5,
                         "error": "couldn't find the account" if st == "failed" else None,
                         "files": [{"name": n, "download": f"/api/runs/run-2/files/{urllib.parse.quote(n)}"}
                                   for n, d in (fake.pending_files or {}).items()]}
                elif cmd == "run.get":
                    fake.polls += 1
                    status = "running" if fake.polls < 2 else fake.flow_status
                    r = {"id": "run-1", "flow": "bofa-transactions", "status": status, "seconds": 9,
                         "error": "couldn't find Download" if status == "failed" else None,
                         "screenshot": "/api/runs/run-1/screenshot" if status == "failed" else None,
                         "files": [{"name": n, "bytes": len(d), "download": f"/api/runs/run-1/files/{n}"}
                                   for n, d in fake.files.items()] if status == "done" else []}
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
                                             "title": "BofA into budget", "sheet": "skip"}},
        }

    def tearDown(self):
        self.fake.server.shutdown()
        self.tmp.cleanup()

    def run_it(self, **kw):
        return pipelines.run_pipeline(self.cfg, "bofa-to-budget", echo=lambda *_: None, poll=0.01, **kw)

    def test_says_which_stage_it_is_on(self):
        said = []
        pipelines.run_pipeline(self.cfg, "bofa-to-budget", echo=said.append, poll=0.01)
        stages = [s for s in said if s.startswith("[")]
        self.assertEqual(stages, ["[1/5] Signing in to the bank", "[5/5] Storing the new transactions"])

    def test_browser_stage(self):
        def at(*log):
            return pipelines.browser_stage({"log": [{"step": s, "ok": True, "detail": d} for s, d in log]}, ACCOUNTS, 3)
        out, signed_in = ("check signed in", "not signed in: running bofa-login"), ("check signed in", None)
        self.assertEqual(at(), (1, "Signing in to the bank"))
        self.assertEqual(at(out), (1, "Signing in to the bank"))
        self.assertEqual(at(out, signed_in), (2, "Downloading account 1 of 3"))
        bills = ("BofA CH Bills: step 2 open Download", None)
        self.assertEqual(at(out, signed_in, bills), (2, "Downloading bills (account 1 of 3): open Download"))
        self.assertEqual(at(signed_in, bills, ("BofA SV2: step 1 open the account", None)),
                         (3, "Downloading savings (account 2 of 3): open the account"))
        sub_step = ("BofA CH Bills: step 5.1 period: the last statement", None)
        self.assertEqual(at(signed_in, sub_step),
                         (2, "Downloading bills (account 1 of 3): period: the last statement"))
        self.assertEqual(at(signed_in, ("BofA CH Bills: step 12.3.1 download", None))[1],
                         "Downloading bills (account 1 of 3): download")

    def test_account_of(self):
        self.assertEqual(account_of("2026-12-17-BofA-CH-Daily-2.csv", ACCOUNTS), "checking")
        self.assertEqual(account_of("2026-12-17-BofA-SV2.csv", ACCOUNTS), "savings")
        self.assertIsNone(account_of("statement.csv", ACCOUNTS))

    def test_runs_flow_fetches_and_uploads_each_account(self):
        r = self.run_it()
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(self.fake.uploads), 3)
        sent = {f["account"]: base64.b64decode(f["data"]) for u in self.fake.uploads for f in u["files"]}
        self.assertEqual(sent, {"checking": b"daily", "bills": b"bills", "savings": b"save"})
        self.assertEqual(set(r["result"]["accounts"]), {"checking", "bills", "savings"})
        kept = sorted(p.name for p in (runs.HOME / "runs" / r["id"]).iterdir())
        self.assertEqual(kept, sorted([*FILES, "run.json"]))
        self.assertEqual(runs.history("bofa-to-budget")[0]["status"], "done")

    def test_dry_run_is_passed_on(self):
        r = self.run_it(dry_run=True)
        self.assertTrue(r["ok"])
        self.assertTrue(self.fake.uploads[0]["dry_run"])

    def lose(self, path, times):
        """Drop the connection the first `times` times a Chromers address with `path` in it is asked for."""
        real, asked = hosts.Chromers.request, []

        def request(host, method, address, *args, **kw):
            if path in address:
                asked.append(address)
                if len(asked) <= times:
                    raise hosts.Unreachable("chromers: can't reach it (Temporary failure in name resolution)")
            return real(host, method, address, *args, **kw)

        for p in (mock.patch.object(hosts.Chromers, "request", request),
                  mock.patch.object(hosts.Chromers, "RETRY_EVERY", 0.01)):
            p.start()
            self.addCleanup(p.stop)
        return asked

    def test_a_lost_connection_is_waited_out(self):
        """The browser goes on without us: 2026-12-30's run gave up on a half-minute network failure."""
        for path in ("run.get", ".csv"):
            with self.subTest(path):
                self.lose(path, 3)
                said = []
                r = pipelines.run_pipeline(self.cfg, "bofa-to-budget", echo=said.append, poll=0.01)
                self.assertTrue(r["ok"], r)
                self.assertEqual(sum("lost the connection" in s for s in said), 1)
                self.assertEqual(sum("connected again" in s for s in said), 1)
                mock.patch.stopall()

    def test_a_connection_that_stays_lost_ends_the_run(self):
        self.lose("run.get", 10**6)
        with mock.patch.object(hosts.Chromers, "LOST_FOR", 0.1):
            r = self.run_it()
        self.assertFalse(r["ok"])
        self.assertIn("Temporary failure in name resolution", r["error"])
        self.assertEqual(self.fake.uploads, [])

    def test_starting_the_flow_is_never_repeated(self):
        asked = self.lose("flow.start", 1)
        r = self.run_it()
        self.assertFalse(r["ok"])
        self.assertEqual(len(asked), 1)

    def test_an_answer_cut_off_or_from_a_proxy_counts_as_unreachable(self):
        host = hosts.Http("x", "http://127.0.0.1:9")
        answer = mock.MagicMock()
        answer.__enter__.return_value.read.side_effect = hosts.http.client.IncompleteRead(b"half")
        with mock.patch.object(hosts.urllib.request, "urlopen", return_value=answer):
            self.assertRaises(hosts.Unreachable, host.request, "GET", "/")
        with mock.patch.object(host, "request", return_value=(502, b"Bad Gateway")):
            self.assertRaises(hosts.Unreachable, host.json, "GET", "/")

    def test_failed_flow_stops_before_budget(self):
        self.fake.flow_status = "failed"
        r = self.run_it()
        self.assertFalse(r["ok"])
        self.assertIn("couldn't find Download", r["error"])
        self.assertIn("/screenshot", r["error"])
        self.assertEqual(self.fake.uploads, [])

    def test_refused_account_diverts_but_others_are_stored(self):
        self.fake.refuse = {"savings"}
        called = []
        with mock.patch.object(pipelines.sheet, "update_budget", lambda *a: called.append(a) or {}):
            r = self.run_it(sheet_mode="write")
        self.assertFalse(r["ok"])
        self.assertEqual(r["status"], "needs-attention")
        self.assertIn("savings refused", r["error"])
        self.assertIn(f"flow_maker retry {r['id']}", r["error"])
        self.assertEqual({a for a, x in r["result"]["accounts"].items() if x["ok"]}, {"checking", "bills"})
        self.assertEqual(called, [])  # no sheet while it needs attention
        self.assertEqual([x["id"] for x in runs.open_issues("bofa-to-budget")], [r["id"]])

        # Still open: the next run that doesn't store savings isn't clean either
        r2 = self.run_it(only=["Daily"])
        self.assertEqual(r2["status"], "needs-attention")
        self.assertIn(f"{r['id']} still needs attention (savings)", r2["error"])

        # The gap is filled: retry sends only the refused file, resolves the run, then does the sheet
        self.fake.refuse = set()
        n = len(self.fake.uploads)
        with mock.patch.object(pipelines.sheet, "update_budget", lambda *a: called.append(a) or {"written": True}):
            r3 = pipelines.run_pipeline(self.cfg, None, echo=lambda *_: None, retry_of=r["id"], sheet_mode="write")
        self.assertTrue(r3["ok"], r3)
        self.assertEqual([f["account"] for u in self.fake.uploads[n:] for f in u["files"]], ["savings"])
        self.assertEqual(len(called), 1)
        self.assertEqual(runs.open_issues("bofa-to-budget"), [])
        old = next(x for x in runs.history() if x["id"] == r["id"])
        self.assertEqual((old["status"], old["resolved_by"]), ("resolved", r3["id"]))

    def test_later_run_storing_the_account_resolves_it(self):
        self.fake.refuse = {"bills"}
        r = self.run_it()
        self.fake.refuse = set()
        r2 = self.run_it()
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(next(x for x in runs.history() if x["id"] == r["id"])["status"], "resolved")

    # --- several files per account: the current period and the newest closed statement ---------------

    STATEMENT = bofa(("11/18/2026", -10, 90), ("12/15/2026", -20, 70))  # closes at 70
    CURRENT = bofa(("12/18/2026", -5, 65), ("12/22/2026", -15, 50))     # starts from 70

    def two_files(self, daily_current, daily_statement, stored=None, first="current"):
        names = {"current": "2026-12-24-BofA-CH-Daily.csv", "statement": "2026-12-24-BofA-CH-Daily-statement.csv"}
        order = ["current", "statement"] if first == "current" else ["statement", "current"]
        data = {"current": daily_current, "statement": daily_statement}
        self.fake.files = {names[k]: data[k] for k in order}
        self.fake.files.update({"2026-12-24-BofA-CH-Bills.csv": EMPTY, "2026-12-24-BofA-SV2.csv": EMPTY})
        self.fake.ledger = Ledger(stored)
        return names

    def sent(self, since=0):
        return [f["name"] for u in self.fake.uploads[since:] for f in u["files"]]

    def test_empty_current_and_statement_is_stored(self):
        names = self.two_files(EMPTY, self.STATEMENT)
        r = self.run_it()
        self.assertTrue(r["ok"], r)
        daily = r["result"]["accounts"]["checking"]
        self.assertEqual((daily["ok"], daily["status"], daily["stored"]), (True, "stored", True))
        self.assertIn("2 rows, 2 new", daily["message"])
        self.assertEqual(self.sent()[0], names["statement"])  # oldest first; the empty file has no dates
        self.assertEqual(r["result"]["accounts"]["bills"]["status"], "empty")

    def test_statement_goes_first_whatever_the_delivery_order(self):
        for first in ("current", "statement"):
            with self.subTest(delivered_first=first):
                self.fake.uploads.clear()
                names = self.two_files(self.CURRENT, self.STATEMENT, stored={"checking": [
                    {"date": "2026-11-18", "description": "Payment 0", "amount": -1000, "balance": 9000}]},
                    first=first)
                r = self.run_it()
                self.assertTrue(r["ok"], r)
                daily = [n for n in self.sent() if "Daily" in n]
                self.assertEqual(daily, [names["statement"], names["current"]])
                self.assertEqual(r["result"]["accounts"]["checking"]["rows"], 4)

    def test_current_alone_after_a_gap_is_refused(self):
        self.two_files(self.CURRENT, EMPTY, stored={"checking": [
            {"date": "2026-11-18", "description": "Payment 0", "amount": -1000, "balance": 9000}]})
        r = self.run_it()
        self.assertEqual(r["status"], "needs-attention")
        self.assertEqual(r["result"]["accounts"]["checking"]["status"], "error")

    def test_refused_statement_and_empty_current_needs_attention(self):
        names = self.two_files(EMPTY, self.STATEMENT, stored={"checking": [
            {"date": "2026-10-01", "description": "x", "amount": -100, "balance": 12345}]})
        r = self.run_it()
        self.assertEqual(r["status"], "needs-attention")
        daily = r["result"]["accounts"]["checking"]
        self.assertFalse(daily["ok"])
        self.assertEqual(daily["status"], "error")  # the empty file's "empty" doesn't hide the refusal
        self.assertIn(names["statement"], daily["message"])
        self.assertEqual(r["result"]["refused"]["checking"]["files"], [names["statement"]])

    def test_only_an_empty_file_does_not_resolve_an_earlier_refusal(self):
        self.fake.refuse = {"checking"}
        r = self.run_it()
        self.assertEqual(r["status"], "needs-attention")
        self.fake.refuse = set()
        self.two_files(EMPTY, EMPTY)
        self.fake.files = {"2026-12-24-BofA-CH-Daily.csv": EMPTY}
        r2 = self.run_it(only=["Daily"])
        self.assertEqual(r2["result"]["accounts"]["checking"]["status"], "empty")
        self.assertEqual(r2["status"], "needs-attention")
        self.assertEqual([x["id"] for x in runs.open_issues("bofa-to-budget")], [r["id"]])

    def test_retry_sends_every_refused_file_oldest_first(self):
        gap = {"checking": [{"date": "2026-10-01", "description": "x", "amount": -100, "balance": 12345}]}
        names = self.two_files(self.CURRENT, self.STATEMENT, stored=gap)
        r = self.run_it()
        self.assertEqual(r["status"], "needs-attention")
        self.assertEqual(sorted(r["result"]["refused"]["checking"]["files"]), sorted(names.values()))
        # The gap is filled: the statement's opening now carries on from what's stored
        self.fake.ledger = Ledger({"checking": [{"date": "2026-11-01", "description": "y", "amount": -1,
                                                 "balance": 10000}]})
        n = len(self.fake.uploads)
        r2 = pipelines.run_pipeline(self.cfg, None, echo=lambda *_: None, retry_of=r["id"])
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(self.sent(n), [names["statement"], names["current"]])
        self.assertEqual(runs.open_issues("bofa-to-budget"), [])

    def test_retry_of_an_old_record_with_one_file(self):
        self.fake.refuse = {"savings"}
        r = self.run_it()
        # Rewrite the record as older Flow Maker wrote it: one "file" per refused account
        path = runs.HOME / "runs" / r["id"] / "run.json"
        data = json.loads(path.read_text())
        data["result"]["refused"] = {"savings": {"file": "2026-12-17-BofA-SV2.csv", "message": "gap"}}
        path.write_text(json.dumps(data))
        self.assertEqual([x["id"] for x in runs.open_issues("bofa-to-budget")], [r["id"]])
        self.fake.refuse = set()
        n = len(self.fake.uploads)
        r2 = pipelines.run_pipeline(self.cfg, None, echo=lambda *_: None, retry_of=r["id"])
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(self.sent(n), ["2026-12-17-BofA-SV2.csv"])
        self.assertEqual(next(x for x in runs.history() if x["id"] == r["id"])["status"], "resolved")

    def test_dry_run_with_statement_and_current_is_not_falsely_refused(self):
        names = self.two_files(self.CURRENT, self.STATEMENT, stored={"checking": [
            {"date": "2026-11-18", "description": "Payment 0", "amount": -1000, "balance": 9000}]})
        r = self.run_it(dry_run=True)
        self.assertTrue(r["ok"], r)
        daily = r["result"]["accounts"]["checking"]
        self.assertTrue(daily["ok"])
        self.assertIn(f"carries on from {names['statement']}", daily["message"])
        self.assertEqual(self.fake.ledger.stored["checking"][0]["balance"], 9000)  # nothing was stored
        # A current file that doesn't carry on from the statement is still caught
        self.fake.uploads.clear()
        self.two_files(bofa(("12/18/2026", -5, 1)), self.STATEMENT, stored={"checking": [
            {"date": "2026-11-18", "description": "Payment 0", "amount": -1000, "balance": 9000}]})
        r = self.run_it(dry_run=True)
        self.assertFalse(r["ok"])
        self.assertEqual(r["result"]["accounts"]["checking"]["status"], "error")

    def test_a_dry_run_refusal_is_not_an_open_issue(self):
        self.fake.refuse = {"bills"}
        r = self.run_it(dry_run=True)
        self.assertEqual(r["status"], "needs-attention")
        self.assertEqual(runs.open_issues("bofa-to-budget"), [])
        n = len(self.fake.uploads)
        r2 = pipelines.run_pipeline(self.cfg, None, echo=lambda *_: None, retry_of=r["id"])
        self.assertFalse(r2["ok"])
        self.assertIn("was a dry run", r2["error"])
        self.assertEqual(len(self.fake.uploads), n)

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

    def test_sigterm_stops_the_browser_and_leaves_a_record(self):
        """Home Runner cancels with SIGTERM: the flow must be stopped too, and the record not left running."""
        self.fake.flow_status = "running"  # a flow that never finishes
        old = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, old)
        cli.stop_on_sigterm()
        timer = threading.Timer(0.3, _thread.interrupt_main, (signal.SIGTERM,))
        timer.start()
        with self.assertRaises(KeyboardInterrupt):
            self.run_it()
        timer.join()
        self.assertTrue(self.fake.stopped)
        [r] = runs.history("bofa-to-budget")
        self.assertEqual(r["status"], "failed")
        self.assertIn("SIGTERM", r["error"])

    def test_summary_for_the_phone(self):
        """No balances, file names or screenshot addresses in a notification."""
        good = {"ok": True, "error": None, "result": {
            "accounts": {"bills": {"ok": True, "status": "stored", "new": 7, "message": "a.csv: x"},
                         "savings": {"ok": True, "status": "stored", "new": 0, "message": "x"}},
            "sheet": {"title": "Budget through 12/23", "written": True, "warning": "Goes negative: Daily on 12/24.",
                      "sheet": "https://docs.google.com/spreadsheets/d/x"}}}
        self.assertEqual(cli.summary(good), ["Bills: 7 new, Savings: nothing new", "Budget through 12/23 (sheet written)",
                                             "Goes negative: Daily on 12/24.", "https://docs.google.com/spreadsheets/d/x"])
        refused = {"ok": False, "error": "bills refused: 2026-BofA-Bills.csv: starts from $1,940.00, not -$970.55.",
                   "result": {"accounts": {"bills": {"ok": False, "status": "error", "message": "x"}}}}
        self.assertEqual(cli.summary(refused), ["Bills: refused", "bills refused: starts from $…, not $…."])
        failed = {"ok": False, "result": {}, "error": "flow bofa-transactions failed: Timed out. Screenshot: http://x/y"}
        self.assertEqual(cli.summary(failed), ["Timed out."])

    def test_sheet_command_says_its_stage_and_record(self):
        """Home Runner's budget-sheet-write job; TaskDeck finds how it went by the "Record:" line."""
        made = {"title": "Budget through 12/23", "warning": None, "written": True, "sheet": "http://sheet"}
        for problem in (None, pipelines.sheet.SheetError("TimeLine has changed")):
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(cli, "load_config", lambda p: self.cfg), \
                    mock.patch.object(pipelines.sheet, "update_budget", side_effect=problem, return_value=made) as job, \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = cli.main(["sheet", "--write"])
            self.assertEqual(job.call_args.args[2], "write")
            record = runs.history("budget-sheet")[0]
            self.assertIn("[1/1] Writing the budget sheet", out.getvalue())
            self.assertIn(f"Record: {record['id']}", out.getvalue() + err.getvalue())
            self.assertEqual((code, record["ok"]), (1, False) if problem else (0, True))
        self.assertTrue(err.getvalue().rstrip().endswith("Stopped: TimeLine has changed"))

    def test_a_missing_export_stores_the_others_and_stops_before_the_sheet(self):
        del self.fake.files["2026-12-17-BofA-SV2.csv"]
        self.cfg["pipelines"]["bofa-to-budget"]["sheet"] = "write"
        with mock.patch.object(pipelines.sheet, "update_budget") as job:
            r = self.run_it()
        job.assert_not_called()
        self.assertEqual((r["ok"], r["status"]), (False, "failed"))
        self.assertIn("no export for savings", r["error"])
        self.assertEqual(sorted(f["account"] for u in self.fake.uploads for f in u["files"]), ["bills", "checking"])
        self.assertEqual(set(r["result"]["accounts"]), {"bills", "checking"})
        self.assertEqual(cli.summary(r)[-1].split(":")[0], "no export for savings")

    def test_only_one_account_wants_only_its_export(self):
        self.fake.files = {"2026-12-17-BofA-SV2.csv": b"save"}
        r = self.run_it(only=["sv2"])
        self.assertTrue(r["ok"], r)

    def test_taskdeck_comes_from_the_main_checkout_unless_set(self):
        sheet = pipelines.sheet
        main, other = Path(self.tmp.name) / "main", Path(self.tmp.name) / "other"
        for root in (main, other):
            (root / "taskdeck" / "jobs" / "budget").mkdir(parents=True)
        with mock.patch.object(sheet, "DEFAULT_TASKDECK_SRC", str(main)), mock.patch.dict(os.environ):
            os.environ.pop(sheet.TASKDECK_ENV, None)
            self.assertEqual(sheet.taskdeck_src({}), main.resolve())
            self.assertEqual(sheet.taskdeck_src({"sheet": {"taskdeck_src": str(other)}}), other.resolve())
            os.environ[sheet.TASKDECK_ENV] = str(other)
            self.assertEqual(sheet.taskdeck_src({}), other.resolve())
            os.environ[sheet.TASKDECK_ENV] = self.tmp.name  # no TaskDeck there: never quietly another copy
            with self.assertRaisesRegex(sheet.SheetError, "no TaskDeck budget job"):
                sheet.taskdeck_src({})
        self.assertNotIn("taskdeck_src", sheet.settings({"sheet": {"taskdeck_src": "x", "key_file": str(
            Path(self.tmp.name) / "token")}, "hosts": {"budget": {"url": "u"}}}))

    def test_code_version_names_the_commit(self):
        import subprocess
        repo = Path(self.tmp.name) / "repo"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "a.py").write_text("x = 1\n")
        git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)
        git("init", "-q", "-b", "main")
        git("add", ".")
        git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "Cash fix")
        version = pipelines.sheet.code_version(repo / "src")
        self.assertRegex(version, r" at [0-9a-f]{7,} on main \(\d{4}-\d\d-\d\d: Cash fix\)$")
        (repo / "src" / "a.py").write_text("x = 2\n")
        self.assertTrue(pipelines.sheet.code_version(repo / "src").endswith("with uncommitted changes"))
        self.assertIn("commit unknown", pipelines.sheet.code_version(Path(self.tmp.name)))

    def test_the_preview_and_the_log_say_which_taskdeck_code_ran(self):
        sheet = pipelines.sheet
        res = mock.Mock(title="Budget through 12/29", warning=None, text="TimeLine ...", payload={})
        job = mock.Mock(**{"run.return_value": mock.Mock(ok=True, result=res)})
        run = runs.Run("budget-sheet", echo=lambda line: None)
        with mock.patch.object(sheet, "_job", return_value=job), \
                mock.patch.object(sheet, "taskdeck_src", return_value=Path("/td")), \
                mock.patch.object(sheet, "code_version", return_value="/td at abc1234 on main (2026-12-28: Cash)"), \
                mock.patch.object(sheet, "settings", return_value={}), \
                mock.patch.object(sheet, "sheet_url", return_value="http://sheet"):
            out = sheet.update_budget({}, run, "preview")
        self.assertIn("abc1234", out["taskdeck"])
        self.assertTrue((run.dir / "budget-preview.txt").read_text().endswith(
            "TaskDeck code: /td at abc1234 on main (2026-12-28: Cash)"))
        self.assertIn({"step": "TaskDeck code", "detail": "/td at abc1234 on main (2026-12-28: Cash)"},
                      [{k: s[k] for k in ("step", "detail")} for s in run.data["steps"]])

    HEAD = b"Date,Description,Amount,Running Bal.,Type,As of\r\n"
    PENDING_CSV = {  # in the run's list: each account's rows file, then its balance file
        "2026-12-30-BofA-CH-Bills-processing.csv": HEAD,
        "2026-12-30-BofA-CH-Bills-balance.csv": b"Balance,As of\r\n123.45,2026-12-30 05:03\r\n",
        "2026-12-30-BofA-CH-Daily-processing.csv": HEAD +
            b"Processing,PURCHASE 12/28 WM SUPERCENTER #2359  ASHTABULA OH,-9.69,80.00,Debit,2026-12-30 05:04\r\n"
            b'Processing,Refund,"1,003.10","1,234.56",Credit,2026-12-30 05:04\r\n',
        "2026-12-30-BofA-CH-Daily-balance.csv": b"Balance,As of\r\n80.00,2026-12-30 05:04\r\n",
        "2026-12-30-BofA-SV2-processing.csv": HEAD,
        "2026-12-30-BofA-SV2-balance.csv": b'Balance,As of\r\n"-1,234.50",2026-12-30 05:05\r\n',
    }

    def with_pending(self, files=None):
        self.cfg["pipelines"]["bofa-to-budget"]["pending_flow"] = "bofa-processing"
        self.fake.pending_files = dict(self.PENDING_CSV if files is None else files)

    def test_pending_rows_are_sent_for_every_account_read(self):
        self.with_pending()
        stages = []
        r = pipelines.run_pipeline(self.cfg, "bofa-to-budget", echo=stages.append, poll=0.01)
        self.assertTrue(r["ok"], r)
        [post] = self.fake.pending_posts
        by = {a["account"]: a for a in post["accounts"]}
        self.assertEqual(set(by), {"checking", "bills", "savings"})
        self.assertEqual((by["bills"]["rows"], by["savings"]["rows"]), ([], []))  # cleared: nothing pending
        self.assertEqual(by["checking"]["rows"], [
            {"description": "PURCHASE 12/28 WM SUPERCENTER #2359 ASHTABULA OH", "amount": -969, "balance": 8000},
            {"description": "Refund", "amount": 100310, "balance": 123456}])
        # a balance with rows; with nothing pending; negative and over 1,000
        self.assertEqual({a: x["balance"] for a, x in by.items()}, {"checking": 8000, "bills": 12345, "savings": -123450})
        self.assertRegex(by["checking"]["captured_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertEqual(r["result"]["pending"], {"ok": True, "stored": {"checking": 2, "bills": 0, "savings": 0},
                                                  "problems": [], "no_balance": []})
        self.assertIn("[6/6] Reading the pending rows", stages)
        self.assertEqual(cli.summary(r), ["Checking: 2 new, Bills: 2 new, Savings: 2 new"])

    def test_pending_is_retried_on_5xx_but_a_400_is_final(self):
        self.with_pending()
        self.fake.pending_answers = [502, 503]
        with mock.patch.object(pipelines.Budget, "PENDING_WAITS", (0, 0, 0, 0)):
            r = self.run_it()
            self.assertTrue(r["result"]["pending"]["ok"], r)
            self.assertEqual(len(self.fake.pending_posts), 3)
            self.fake.pending_posts, self.fake.pending_answers, self.fake.polls = [], [400], 0
            r = self.run_it()
        self.assertEqual(len(self.fake.pending_posts), 1)
        self.assertTrue(r["ok"], r)  # the run carries on
        self.assertIn("HTTP 400", r["result"]["pending"]["problems"][0])
        self.assertTrue(cli.summary(r)[-1].startswith("Pending rows not updated: budget: pending rows refused (HTTP 400)"))

    def test_a_failed_capture_doesnt_stop_the_exports_or_the_sheet(self):
        names = list(self.PENDING_CSV)[:3]  # Bills' pair, then Daily's rows: Daily's balance step failed
        self.with_pending({k: self.PENDING_CSV[k] for k in names})
        self.fake.pending_status = "failed"
        self.cfg["pipelines"]["bofa-to-budget"]["sheet"] = "write"
        made = {"title": "Budget through 12/29", "warning": None, "written": True, "sheet": "http://sheet"}
        with mock.patch.object(pipelines.sheet, "update_budget", return_value=made) as job:
            r = self.run_it()
        job.assert_called_once()
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(self.fake.uploads), 3)
        [post] = self.fake.pending_posts  # what was read is still sent; savings is left as the service had it
        self.assertEqual({a["account"]: (len(a["rows"]), a["balance"]) for a in post["accounts"]},
                         {"bills": (0, 12345), "checking": (2, None)})
        self.assertEqual(r["result"]["pending"]["problems"],
                         ["flow bofa-processing failed: couldn't find the account", "savings: not read"])
        self.assertEqual(r["result"]["pending"]["no_balance"], ["checking: no balance file"])
        said = "\n".join(cli.summary(r))
        self.assertIn("Pending rows not updated: flow bofa-processing failed", said)
        self.assertIn("No bank balance with the pending rows: checking: no balance file", said)

    def test_a_bad_pending_file_leaves_that_account_alone(self):
        files = dict(self.PENDING_CSV)
        files["2026-12-30-BofA-SV2-processing.csv"] = b"Date,Description,Amount\r\nProcessing,X,n/a\r\n"
        self.with_pending(files)
        r = self.run_it()
        self.assertEqual(sorted(a["account"] for a in self.fake.pending_posts[0]["accounts"]), ["bills", "checking"])
        self.assertEqual(r["result"]["pending"]["problems"], ["savings: row 1: the amount 'n/a' isn't a plain number"])

    def test_balance_files_with_a_number_and_only_their_own_runs(self):
        files = {k.replace("Bills-balance.csv", "Bills-balance-2.csv").replace("SV2-processing.csv", "SV2-processing-3.csv"): v
                 for k, v in self.PENDING_CSV.items()}
        del files["2026-12-30-BofA-CH-Daily-balance.csv"]  # missing: null, never an older one
        self.with_pending(files)
        r = self.run_it()
        by = {a["account"]: a["balance"] for a in self.fake.pending_posts[0]["accounts"]}
        self.assertEqual(by, {"bills": 12345, "checking": None, "savings": -123450})
        self.assertEqual(r["result"]["pending"]["no_balance"], ["checking: no balance file"])
        self.assertTrue(r["result"]["pending"]["ok"])  # the rows were all updated

    def test_a_balance_file_is_never_read_as_rows(self):
        self.with_pending({k: v for k, v in self.PENDING_CSV.items() if "balance" in k})  # only balance files
        r = self.run_it()
        self.assertEqual(self.fake.pending_posts, [])  # no account sent with rows: [] on the strength of a balance
        self.assertEqual(sorted(r["result"]["pending"]["problems"]), ["bills: not read", "checking: not read", "savings: not read"])

    def test_page_balance(self):
        self.assertEqual(pipelines.page_balance(b'Balance,As of\r\n"-1,234.50",2026-12-30 05:03\r\n'), -123450)
        self.assertEqual(pipelines.page_balance(b"Balance,As of\r\n0.07,2026-12-30 05:03\r\n"), 7)
        for bad in (b"Balance,As of\r\n", b"Balance,As of\r\n1.00,x\r\n2.00,y\r\n", b"Balance,As of\r\nn/a,x\r\n",
                    b"Amount\r\n1.00\r\n", b""):
            with self.assertRaises(ValueError):
                pipelines.page_balance(bad)

    def test_an_unreadable_balance_is_null_and_said(self):
        files = dict(self.PENDING_CSV)
        files["2026-12-30-BofA-SV2-balance.csv"] = b"Balance,As of\r\n,2026-12-30 05:05\r\n"
        self.with_pending(files)
        r = self.run_it()
        by = {a["account"]: a["balance"] for a in self.fake.pending_posts[0]["accounts"]}
        self.assertIsNone(by["savings"])
        self.assertEqual(r["result"]["pending"]["no_balance"], ["savings: the balance '' isn't a plain amount"])

    def test_no_pending_visit_in_a_dry_run_or_from_earlier_files(self):
        self.with_pending()
        self.run_it(dry_run=True)
        self.assertEqual(self.fake.pending_posts, [])

    def test_cents(self):
        self.assertEqual([pipelines.cents(x) for x in ("-9.69", "1,234.56", "$3", "", "n/a", "1.005", None)],
                         [-969, 123456, 300, None, None, None, None])

    def test_runs_json(self):
        self.run_it()
        self.run_it(dry_run=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["runs", "bofa-to-budget", "--json", "--limit", "1"])
        [r] = json.loads(out.getvalue())
        self.assertTrue(r["result"]["dry_run"])


if __name__ == "__main__":
    unittest.main()

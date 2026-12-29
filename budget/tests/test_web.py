import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import web  # noqa: E402
from test_budget import EXPORT, OTHER, args_for, rows  # noqa: E402


def serve(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), web.make_handler(args_for(tmp_path)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def post(url, data):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, method="POST")) as r:
            return r.status, json.load(r)["message"]
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)["message"]


def test_page_lists_accounts(tmp_path):
    server, base = serve(tmp_path)
    try:
        html = urllib.request.urlopen(base + "/").read().decode()
    finally:
        server.shutdown()
    assert all(f'value="{a}"' in html for a in web.ACCOUNTS)
    assert json.dumps(web.ACCOUNT_HINTS) in html  # file-name check that warns on a mismatched account
    assert set(web.ACCOUNT_HINTS) == set(web.ACCOUNTS)


def test_upload_is_stored_and_archived_right_away(tmp_path):
    server, base = serve(tmp_path)
    try:
        status, msg = post(base + "/upload?account=bills&name=../../evil%20name.csv", EXPORT.encode())
        status2, _ = post(base + "/upload?account=checking&name=daily.csv", OTHER.encode())
    finally:
        server.shutdown()
    assert (status, status2) == (200, 200)
    assert msg == "stored as upload #1: 4 rows, 4 new (0 already stored) -> bills"
    saved = list((tmp_path / "archive" / "bills").iterdir())
    assert len(saved) == 1 and saved[0].name.endswith("-evil_name.csv")
    assert sorted({r[5] for r in rows(tmp_path / "b.db")}) == ["bills", "checking"]


def test_mismatched_balance_needs_force(tmp_path):
    server, base = serve(tmp_path)
    try:
        post(base + "/upload?account=checking&name=daily.csv", EXPORT.encode())
        refused = post(base + "/upload?account=checking&name=save.csv", OTHER.encode())
        forced = post(base + "/upload?account=checking&name=save.csv&force=1", OTHER.encode())
    finally:
        server.shutdown()
    assert refused[0] == 409 and "doesn't look like checking" in refused[1]
    assert forced[0] == 200
    assert len(rows(tmp_path / "b.db")) == 5


def test_bad_uploads_are_refused_and_not_saved(tmp_path):
    server, base = serve(tmp_path)
    try:
        bad_file = post(base + "/upload?account=checking&name=x.csv", b"Posted Date,Payee\n1,2\n")
        bad_account = post(base + "/upload?account=../etc&name=x.csv", EXPORT.encode())
    finally:
        server.shutdown()
    assert bad_file[0] == 400 and "header" in bad_file[1]
    assert bad_account[0] == 400
    assert not (tmp_path / "archive").exists()


def test_page_script_parses(tmp_path):
    """A syntax error in the page's script silently disables uploading; catch it here (needs node)."""
    import re
    import shutil
    import subprocess
    if not shutil.which("node"):
        import pytest
        pytest.skip("node not installed")
    server, base = serve(tmp_path)
    try:
        html = urllib.request.urlopen(base + "/").read().decode()
    finally:
        server.shutdown()
    script = tmp_path / "page.js"
    script.write_text(re.search(r"<script>(.*)</script>", html, re.S).group(1))
    result = subprocess.run(["node", "--check", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_transactions_feed(tmp_path):
    server, base = serve(tmp_path)
    try:
        post(base + "/upload?account=checking&name=daily.csv", EXPORT.encode())
        everything = json.load(urllib.request.urlopen(base + "/api/transactions"))
        recent = json.load(urllib.request.urlopen(base + "/api/transactions?since=2026-01-03"))
        try:
            urllib.request.urlopen(base + "/api/transactions?since=yesterday")
            bad = None
        except urllib.error.HTTPError as e:
            bad = e.code
    finally:
        server.shutdown()
    assert everything["accounts"] == {"checking": {"balance": 129000, "as_of": "2026-01-05"}}
    assert len(everything["transactions"]) == 4
    assert [t["date"] for t in recent["transactions"]] == ["2026-01-03", "2026-01-05"]
    assert set(recent["transactions"][0]) == {"account", "date", "description", "amount", "balance", "category", "store"}
    assert everything["pending"] == [] and everything["pending_captured"] == {}
    assert bad == 400


def post_json(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_api_upload_works_out_accounts_and_stores_all_or_nothing(tmp_path):
    import base64
    from test_budget import BILLS, NEXT

    def f(name, text, account=None):
        return {"name": name, "account": account, "data": base64.b64encode(text.encode()).decode()}

    server, base = serve(tmp_path)
    try:
        post(base + "/upload?account=checking&name=daily.csv", EXPORT.encode())
        post(base + "/upload?account=savings&name=save.csv", OTHER.encode())
        post(base + "/upload?account=bills&name=bills.csv", BILLS.encode())
        dry = post_json(base + "/api/upload", {"files": [f("stmt.csv", NEXT)], "dry_run": True})
        refused = post_json(base + "/api/upload", {"files": [f("stmt.csv", NEXT), f("stmt(1).csv", OTHER, "bills")]})
        stored = post_json(base + "/api/upload", {"files": [f("stmt.csv", NEXT)]})
        empty = post(base + "/upload?account=bills&name=x.csv", b"No transactions during this period.")
    finally:
        server.shutdown()
    assert dry[0] == 200 and dry[1]["results"][0]["account"] == "checking"
    assert refused[0] == 409 and [r["status"] for r in refused[1]["results"]] == ["ok", "error"]
    assert stored[0] == 200 and stored[1]["results"][0]["status"] == "stored"
    assert empty == (200, "no transactions in this download: nothing to store")
    assert len(rows(tmp_path / "b.db")) == 7


def test_categorize_gives_each_description_its_rules_category(tmp_path):
    (tmp_path / "stores.tsv").write_text("pattern\tstore\nSUNOCO\tSunoco\n")
    server, base = serve(tmp_path)
    try:
        got = json.load(urllib.request.urlopen(base + "/api/categorize?d=Sunoco%20Madison&d=Corner%20Store"))
        try:
            urllib.request.urlopen(base + "/api/categorize")
            bad = None
        except urllib.error.HTTPError as e:
            bad = e.code
    finally:
        server.shutdown()
    assert got == {"categories": ["Gas", None], "stores": ["Sunoco", None]}
    assert bad == 400



def post_json(url, body):
    req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_pending_rows_replace_the_last_capture_and_come_in_the_feed(tmp_path):
    (tmp_path / "rules.txt").write_text("NETFLIX = Netflix\nGET GO = Motor Fuel\n")
    (tmp_path / "stores.tsv").write_text("pattern\tstore\nGET GO\tGetGo\n")
    server, base = serve(tmp_path)
    try:
        first = post_json(base + "/api/pending", {"accounts": [
            {"account": "checking", "captured_at": "2026-12-28T20:40:00-05:00", "rows": [
                {"description": "PURCHASE 12/28 WM SUPERCENTER #2359 ASHTABULA OH", "amount": -969, "balance": 8000},
                {"description": "PURCHASE 12/26 GET GO #3357 PAINESVILLE OH", "amount": -4296, "balance": 14640}]},
            {"account": "bills", "captured_at": "2026-12-28T20:40:00-05:00", "rows": [
                {"description": "PURCHASE 12/25 NETFLIX.COM LOS GATOS CA", "amount": -2134, "balance": 40097}]}]})
        feed = json.load(urllib.request.urlopen(base + "/api/transactions"))
        # The next capture of Daily replaces Daily's rows only; Bills stays as it was.
        again = post_json(base + "/api/pending", {"accounts": [
            {"account": "checking", "captured_at": "2026-12-30T05:10:00-05:00", "balance": 51234, "rows": []}]})
        later = json.load(urllib.request.urlopen(base + "/api/transactions"))
        bad = post_json(base + "/api/pending", {"accounts": [
            {"account": "bills", "captured_at": "2026-12-30T10:10:00Z", "rows": [{"description": "X", "amount": 1.5}]}]})
        after_bad = json.load(urllib.request.urlopen(base + "/api/transactions"))
    finally:
        server.shutdown()
    assert first == (200, {"ok": True, "stored": {"checking": 2, "bills": 1}})
    assert feed["pending"] == [
        {"account": "bills", "date": "2026-12-25", "description": "PURCHASE 12/25 NETFLIX.COM LOS GATOS CA",
         "amount": -2134, "balance": 40097, "category": "Netflix", "store": None},
        {"account": "checking", "date": "2026-12-28", "description": "PURCHASE 12/28 WM SUPERCENTER #2359 ASHTABULA OH",
         "amount": -969, "balance": 8000, "category": None, "store": None},
        {"account": "checking", "date": "2026-12-26", "description": "PURCHASE 12/26 GET GO #3357 PAINESVILLE OH",
         "amount": -4296, "balance": 14640, "category": "Motor Fuel", "store": "GetGo"}]
    assert feed["pending_captured"]["checking"] == {"captured_at": "2026-12-28T20:40:00-05:00", "rows": 2,
                                                  "balance": 8000}
    assert again[0] == 200 and [p["account"] for p in later["pending"]] == ["bills"]
    assert later["pending_captured"]["checking"] == {"captured_at": "2026-12-30T05:10:00-05:00", "rows": 0,
                                                    "balance": 51234}
    assert bad[0] == 400 and "bills row 1" in bad[1]["message"]
    assert after_bad["pending"] == later["pending"]  # nothing changed

"""Upload page for the budget drop folder, plus the watcher, in one process.

    python budget/web.py                 # http://<this machine>:8092
    python budget/web.py --port 8091

GET /api/transactions?since=YYYY-MM-DD is a read-only JSON feed of balances and transactions, for the
TaskDeck budget jobs. GET /api/categorize?d=...&d=... gives rules.txt's category and stores.tsv's store for each
description (Update budget's cash receipts). POST /api/pending replaces each account's pending rows (Flow Maker). POST /api/upload takes a batch of exports (TaskDeck's Upload bank exports): every file is
checked, its account worked out when not given, and they're all stored or none.

An upload is checked (a Bank of America export whose running balance fits the account), archived and
stored right away; categorizing follows in the background. The watcher still handles files saved into the
drop folder. No login: keep it on the home network / Tailscale.
"""

import argparse
import base64
import json
import os
import re
import sys
import tempfile
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import budget  # noqa: E402

MAX_BYTES = 10 * 1024 * 1024
ACCOUNTS = budget.ACCOUNTS
ACCOUNT_HINTS = budget.ACCOUNT_HINTS  # file-name words per account: the page warns before a mismatched upload
MAX_BATCH_BYTES = 3 * MAX_BYTES * 4 // 3 + 4096  # three exports, base64 in JSON

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Budget Upload</title>
<style>
  :root { --bg: #f6f6f4; --fg: #1d1d1b; --muted: #6b6b66; --line: #cfcfc8; --accent: #2f6f4f; --bad: #a33; }
  @media (prefers-color-scheme: dark) {
    :root { --bg: #161615; --fg: #ececea; --muted: #9a9a94; --line: #3a3a37; --accent: #6fbf8f; --bad: #e77; }
  }
  body { background: var(--bg); color: var(--fg); font: 16px/1.5 system-ui, sans-serif; margin: 0; padding: 24px 16px; }
  main { max-width: 520px; margin: 0 auto; }
  h1 { font-size: 1.4rem; margin: 0 0 4px; }
  p { color: var(--muted); margin: 0 0 20px; }
  label { display: block; font-weight: 600; margin-bottom: 6px; }
  select { font: inherit; font-size: 4rem; font-weight: 600; padding: 3.5rem 1rem; width: 100%;
           margin-bottom: 16px; background: var(--bg); color: var(--fg);
           border: 2px solid var(--line); border-radius: 10px; }
  #drop { border: 2px dashed var(--line); border-radius: 10px; padding: 36px 16px; text-align: center; cursor: pointer; }
  #drop.over { border-color: var(--accent); }
  #log { margin-top: 20px; padding: 0; list-style: none; }
  #log li { padding: 8px 0; border-top: 1px solid var(--line); }
  .ok { color: var(--accent); } .bad { color: var(--bad); }
</style></head>
<body><main>
  <h1>Budget upload</h1>
  <p>Bank of America: Download transactions &rarr; Microsoft Excel format. Re-uploading overlapping dates is fine.</p>
  <label for="account">Account</label>
  <select id="account">__OPTIONS__</select>
  <div id="drop">Drop CSV files here, or tap to choose
    <input id="file" type="file" accept=".csv,text/csv" multiple hidden></div>
  <ul id="log"></ul>
</main>
<script>
const drop = document.getElementById('drop'), input = document.getElementById('file');
const log = document.getElementById('log'), account = document.getElementById('account');
try { account.value = localStorage.getItem('account') || account.value; } catch (e) {}
account.onchange = () => { try { localStorage.setItem('account', account.value); } catch (e) {} };
drop.onclick = () => input.click();
input.onchange = () => send(input.files);
drop.ondragover = e => { e.preventDefault(); drop.classList.add('over'); };
drop.ondragleave = () => drop.classList.remove('over');
drop.ondrop = e => { e.preventDefault(); drop.classList.remove('over'); send(e.dataTransfer.files); };
const HINTS = __HINTS__;
// The account a file name points to, or null when it names none (or more than one).
function guess(name) {
  const n = name.toLowerCase();
  const hits = Object.keys(HINTS).filter(a => HINTS[a].some(w => n.includes(w)));
  return hits.length === 1 ? hits[0] : null;
}
async function send(files) {
  for (const f of files) {
    const g = guess(f.name);
    if (g && g !== account.value &&
        !confirm(`"${f.name}" looks like a ${g} file, but the account selected is ${account.value}.\n\n` +
                 `OK: upload it to ${account.value} anyway.\nCancel: skip it (then pick ${g} and drop it again).`)) {
      const li = document.createElement('li');
      li.className = 'bad';
      li.textContent = f.name + ': skipped (account mismatch)';
      log.prepend(li);
      continue;
    }
    const li = document.createElement('li');
    li.textContent = f.name + ': uploading...';
    log.prepend(li);
    try {
      const url = 'upload?account=' + encodeURIComponent(account.value) + '&name=' + encodeURIComponent(f.name);
      let r = await fetch(url, { method: 'POST', body: f });
      let j = await r.json();
      // 409: the running balance doesn't fit this account. Ask, and only then store it anyway.
      if (r.status === 409 && confirm(`${f.name} ${j.message}\n\n` +
                                      `OK: store it in ${account.value} anyway.\nCancel: don't store it.`)) {
        r = await fetch(url + '&force=1', { method: 'POST', body: f });
        j = await r.json();
      }
      li.className = r.ok ? 'ok' : 'bad';
      li.textContent = f.name + ': ' + j.message;
    } catch (e) {
      li.className = 'bad';
      li.textContent = f.name + ': ' + e;
    }
  }
  input.value = '';
}
</script></body></html>
"""


def make_handler(opts):
    """opts: budget.py's parsed options (db, rules, suggestions, llm_*)."""

    def refresh():
        db = budget.connect(opts.db)
        try:
            budget.refresh(db, opts)
        except Exception:
            traceback.print_exc()
        finally:
            db.close()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, status, body, ctype="application/json"):
            data = body.encode() if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def message(self, status, text):
            self.reply(status, json.dumps({"message": text}))

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/api/transactions":
                return self.api_transactions(parse_qs(url.query).get("since", [""])[0])
            if url.path == "/api/categorize":
                return self.api_categorize(parse_qs(url.query))
            if url.path != "/":
                return self.reply(404, "not found", "text/plain")
            options = "".join(f'<option value="{a}">{a}</option>' for a in ACCOUNTS)
            page = PAGE.replace("__OPTIONS__", options).replace("__HINTS__", json.dumps(ACCOUNT_HINTS))
            self.reply(200, page, "text/html; charset=utf-8")

        def api_transactions(self, since):
            """Read-only feed for the TaskDeck budget jobs: balances, plus transactions from ``since`` on."""
            if since and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
                return self.message(400, "since must be YYYY-MM-DD")
            db = budget.connect(opts.db)
            try:
                self.reply(200, json.dumps(budget.feed(db, since or None)))
            finally:
                db.close()

        def api_categorize(self, query):
            """The category rules.txt and the store stores.tsv give each description (``d``, repeated), for an
            account (default cash): Update budget names the Line and Description of a cash receipt it puts on the
            Cash tab with them. Read-only."""
            descriptions = query.get("d", [])
            if not descriptions or len(descriptions) > 200:
                return self.message(400, "give 1 to 200 descriptions as d=...")
            account = query.get("account", ["cash"])[0]
            try:
                rules = budget.load_rules(opts.rules)
                stores = budget.load_stores(getattr(opts, "stores", None) or budget.stores_path(opts.rules))
            except ValueError as e:
                return self.message(500, str(e))
            self.reply(200, json.dumps({"categories": [budget.match(rules, d, account) for d in descriptions],
                                        "stores": [budget.store_of(stores, d) for d in descriptions]}))

        def do_POST(self):
            url = urlparse(self.path)
            if url.path == "/api/pending":
                return self.api_pending()
            if url.path == "/api/upload":
                return self.api_upload()
            if url.path != "/upload":
                return self.message(404, "not found")
            q = parse_qs(url.query)
            account = q.get("account", [""])[0]
            if account not in ACCOUNTS:
                return self.message(400, f"unknown account {account!r}")
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= MAX_BYTES:
                return self.message(400, "empty file, or larger than 10 MB")
            data = self.rfile.read(size)
            if budget.is_empty_export(data):
                return self.message(200, "no transactions in this download: nothing to store")

            name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(q.get("name", ["upload"])[0]).stem)[:60] + ".csv"
            force = q.get("force", [""])[0] == "1"
            fd, tmp = tempfile.mkstemp(suffix=".csv")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            db = budget.connect(opts.db)
            try:
                with budget.LOCK:
                    imp = budget.import_file(db, tmp, account, force=force, name=name, move=True)
            except budget.BalanceMismatch as e:
                return self.message(409, str(e))
            except Exception as e:
                return self.message(400, f"not saved: {e}".replace(tmp, "file"))
            finally:
                db.close()
                if os.path.exists(tmp):
                    os.unlink(tmp)
            print(f"upload: {name}: {budget.describe(imp)}" + (" (balance check overridden)" if force else ""),
                  flush=True)
            threading.Thread(target=refresh, daemon=True).start()
            self.message(200, f"stored as {budget.describe(imp)}")

        def api_upload(self):
            """A batch of exports, all stored or none (TaskDeck's Upload bank exports job). JSON body:
            {"files": [{"name", "data" (base64), "account" (or null: work it out)}], "force", "dry_run"}."""
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= MAX_BATCH_BYTES:
                return self.message(400, "empty request, or larger than three 10 MB files")
            try:
                body = json.loads(self.rfile.read(size))
                files = [{"name": Path(str(f.get("name") or "upload.csv")).name,
                          "account": f.get("account") or None,
                          "data": base64.b64decode(f["data"])} for f in body["files"]]
            except (ValueError, KeyError, TypeError) as e:
                return self.message(400, f"bad request: {e}")
            if not files:
                return self.message(400, "no files")
            bad = [f["account"] for f in files if f["account"] and f["account"] not in ACCOUNTS]
            if bad:
                return self.message(400, f"unknown account {bad[0]!r}")
            dry_run = bool(body.get("dry_run"))
            db = budget.connect(opts.db)
            try:
                with budget.LOCK:
                    ok, results = budget.upload_batch(db, files, force=bool(body.get("force")), dry_run=dry_run)
            except Exception as e:
                return self.message(500, f"not saved: {e}")
            finally:
                db.close()
            stored = [r for r in results if r["status"] == "stored"]
            for r in stored:
                print(f"upload: {r['name']}: {r['message']}", flush=True)
            if stored:
                threading.Thread(target=refresh, daemon=True).start()
            self.reply(200 if ok else 409, json.dumps({"ok": ok, "dry_run": dry_run, "results": results}))

        def api_pending(self):
            """The bank's pending ("Processing") rows, read off its activity page (Flow Maker, through Chromer's
            Odyssey). Each account given is replaced whole; one not given is left as it was. JSON body:
            {"accounts": [{"account", "captured_at", "rows": [{"description", "amount", "balance", "date"}]}]}."""
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= 1_000_000:
                return self.message(400, "empty request, or larger than 1 MB")
            try:
                accounts = json.loads(self.rfile.read(size))["accounts"]
                assert isinstance(accounts, list) and accounts
            except (ValueError, KeyError, TypeError, AssertionError):
                return self.message(400, 'send {"accounts": [{"account", "captured_at", "rows": [...]}]}')
            db = budget.connect(opts.db)
            try:
                rules = budget.load_rules(opts.rules)
                stores = budget.load_stores(getattr(opts, "stores", None) or budget.stores_path(opts.rules))
                with budget.LOCK:
                    stored = budget.store_pending(db, accounts, rules, stores)
            except ValueError as e:
                return self.message(400, f"nothing stored: {e}")
            finally:
                db.close()
            print("pending: " + ", ".join(f"{a} {n}" for a, n in stored.items()), flush=True)
            self.reply(200, json.dumps({"ok": True, "stored": stored}))

        def log_message(self, *a):
            pass

    return Handler


def main(argv=None):
    p = argparse.ArgumentParser(description="Budget upload page + drop folder watcher")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=int(os.environ.get("BUDGET_PORT", 8092)))
    p.add_argument("--no-watch", action="store_true", help="serve the page only (another process watches)")
    args, rest = p.parse_known_args(argv)
    drop = os.environ.get("BUDGET_DROP", budget.DEFAULT_DROP)
    opts = budget.build_parser().parse_args(rest + ["categorize"])

    if not args.no_watch:
        def watch():
            try:
                budget.main(rest + ["watch", "--folder", str(drop)])
            except BaseException:
                traceback.print_exc()
            finally:  # never keep taking uploads that nothing will process; systemd restarts us
                print("watcher stopped; exiting", file=sys.stderr, flush=True)
                os._exit(1)
        threading.Thread(target=watch, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(opts))
    print(f"upload page on http://{args.host}:{args.port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

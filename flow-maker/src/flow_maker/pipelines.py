"""Pipelines: steps across hosts, with the files passed along. Each takes (config, run) and returns its result.

bofa-to-budget
  1. start the Chromers flow (it signs in with the browser's saved password when needed)
  2. wait for it, then fetch every CSV it delivered
  3. send each file to the budget service on its own, an account's files oldest first by the dates inside them
     (the newest closed statement before the current period: a later file only fits once the earlier one is
     stored). An account's files make one result: refused if any file is, else stored if any file had
     transactions, else empty. A refused file (its balance check failed:
     usually days missing between downloads) doesn't hold back the others, but it diverts the run: status
     needs-attention, no sheet step, and the reason reported. Nothing is ever forced in. It stays open until
     that account is stored: `flow_maker retry RUN_ID` once the gap is filled, or any later run that stores it.
  4. the pending rows (pending_flow, e.g. bofa-processing): the Chromers flow reads each account's "Processing"
     rows off its activity page, and they go to the budget service's /api/pending, every account read replacing
     what it had (rows: [] when nothing is pending). If this fails, the run carries on and says so.
  5. the budget sheet: TaskDeck's Update budget, then (sheet = "write") Write to sheet. Skipped while any
     run needs attention.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import runs, sheet
from .hosts import Budget, Chromers, HostError, client
from .runs import Run


class PipelineError(RuntimeError):
    pass


class NeedsAttention(RuntimeError):
    """The run finished, but something must be resolved before the pipeline is clean."""

    def __init__(self, message: str, result: dict):
        super().__init__(message)
        self.result = result


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def account_of(file_name: str, accounts: dict[str, str]) -> str | None:
    """Which budget account a delivered file is, from the flow's account name in its file name
    ("2026-12-17-BofA-CH-Daily-2.csv" -> "BofA CH Daily" -> checking). The longest name wins."""
    name = _slug(file_name)
    hits = sorted((v for v in accounts if _slug(v) in name), key=len, reverse=True)
    return accounts[hits[0]] if hits else None


def browser_stage(flow_run: dict, accounts: dict[str, str], count: int) -> tuple[int, str]:
    """(stage, words) for a browser flow in progress, from its log: 1 is signing in, then one per account.
    The log has the steps that are finished, so once signed in it is on the first account."""
    seen, signed_in, last = [], False, ""
    for entry in flow_run.get("log") or []:
        step = entry.get("step") or ""
        if step == "check signed in" and entry.get("ok"):
            signed_in = "not signed in" not in (entry.get("detail") or "")
        name = next((a for a in sorted(accounts, key=len, reverse=True) if step.startswith(a + ":")), None)
        if name:
            if name not in seen:
                seen.append(name)
            last = re.sub(r"^step \d+(\.\d+)* ", "", step[len(name) + 1:].strip())
    if seen:
        at = min(len(seen), count)
        return 1 + at, f"Downloading {accounts[seen[-1]]} (account {at} of {count})" + (f": {last}" if last else "")
    if signed_in:
        return 2, f"Downloading account 1 of {count}"
    return 1, "Signing in to the bank"


def bofa_to_budget(cfg: dict, run: Run, only: list[str] | None = None, dry_run: bool = False,
                   from_run: str | None = None, poll: float = 5, sheet_mode: str | None = None) -> dict:
    spec = cfg["pipelines"]["bofa-to-budget"]
    chromers: Chromers = client("chromers", cfg["hosts"]["chromers"])
    chromers.on_lost = lambda message: run.echo(f"   {message}")
    budget: Budget = client("budget", cfg["hosts"]["budget"])
    accounts: dict[str, str] = spec["accounts"]

    count = len(only) if only else len(accounts)
    mode = sheet_mode or spec.get("sheet", "preview")
    read_pending = bool(spec.get("pending_flow")) and not (dry_run or from_run)
    # sign in, accounts, store, pending rows, sheet
    run.stages = 1 + count + 1 + read_pending + (0 if dry_run or mode == "skip" else 1)

    # 1-2. The flow, or (from_run) the files of a run that already happened
    if from_run:
        flow_run = chromers.run(from_run)
        run.step("use an earlier flow run", detail=from_run)
    else:
        flow_run_id = chromers.start(spec["flow"], only)
        run.step(f"start flow {spec['flow']}", detail=f"run {flow_run_id}", flow_run=flow_run_id)
        run.stage(1, "Signing in to the bank")
        try:
            flow_run = chromers.wait(flow_run_id, every=poll,
                                     on_change=lambda r: run.echo(f"   {spec['flow']}: {r['status']}"),
                                     on_poll=lambda r: r["status"] in ("starting", "running")
                                     and run.stage(*browser_stage(r, accounts, count)))
        except KeyboardInterrupt:  # stop the browser too, not just this side
            try:
                chromers.call("flow.stop")
            except HostError:
                pass
            raise
    run.data["result"]["flow_run"] = flow_run["id"]
    if flow_run["status"] != "done":
        shot = f" Screenshot: {chromers.url}{flow_run['screenshot']}" if flow_run.get("screenshot") else ""
        raise PipelineError(f"flow {flow_run['flow']} {flow_run['status']}: {flow_run.get('error') or 'no reason given'}."
                            + shot)
    run.step(f"flow {flow_run['flow']} done", detail=f"{len(flow_run['files'])} files in {flow_run['seconds']}s")

    run.stage(1 + count + 1, "Checking the files" if dry_run else "Storing the new transactions")
    files = []
    for f in flow_run["files"]:
        account = account_of(f["name"], accounts)
        if not account:
            raise PipelineError(f"{f['name']}: none of the account names {list(accounts)} is in its name; "
                                "add it to [pipelines.bofa-to-budget] accounts in flow-maker.toml")
        if f.get("missing"):
            raise PipelineError(f"{f['name']} is gone from the flow's folder on the Chromers machine")
        data = chromers.fetch(f["download"])
        run.keep(f["name"], data)
        files.append((f["name"], account, data))
        run.step(f"fetch {f['name']}", detail=f"{account}, {len(data)} bytes")
    if not files:
        raise PipelineError("the flow delivered no files")

    # 3. The budget service, one account at a time
    accounts_out = store(budget, run, [(name, account, data) for name, account, data in files], dry_run)
    result = {"flow_run": flow_run["id"], "dry_run": dry_run, "accounts": accounts_out}
    if read_pending:
        run.stage(1 + count + 2, "Reading the pending rows")
        result["pending"] = capture_pending(chromers, budget, run, spec["pending_flow"], accounts, only, poll)
    else:
        run.step("pending rows", detail="skipped (" + ("no pending_flow" if not spec.get("pending_flow") else
                                                         "dry run" if dry_run else "earlier files, no bank visit") + ")")
    # An account the flow brought back no file for would otherwise just be left out: store the others, then stop
    # before the sheet, which would be worked out without it.
    wanted = [a for a in accounts if not only or any(w.lower() in a.lower() for w in only)]
    missing = [accounts[a] for a in wanted if accounts[a] not in accounts_out]
    if missing:
        result["missing"] = missing
        run.data["result"].update(result)
        run.step("update the budget sheet", ok=False, detail="skipped: an account's export is missing")
        raise PipelineError(f"no export for {', '.join(missing)}: the flow finished without its file. "
                            "The other accounts were checked" + ("" if dry_run else " and stored")
                            + "; the sheet wasn't updated.")
    return finish_budget(cfg, run, "bofa-to-budget", result, dry_run, sheet_mode)


def cents(text: str | None) -> int | None:
    """ "-1,234.50" -> -123450. None for an empty cell or anything that isn't a plain amount."""
    t = (text or "").replace(",", "").replace("$", "").strip()
    try:
        c = Decimal(t) * 100
    except InvalidOperation:
        return None
    return int(c) if t and c == c.to_integral_value() else None


def pending_rows(data: bytes) -> list[dict]:
    """The rows of a pending-rows file (the Chromers save-rows step: Date, Description, Amount, Running Bal., ...),
    in the bank's order, for /api/pending. Headings only means nothing is pending. A row whose amount isn't a
    plain number, or a file without those headings, is a ValueError: better no update than a wrong one."""
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig", errors="replace")))
    if not {"Description", "Amount"} <= set(reader.fieldnames or ()):
        raise ValueError(f"not a pending-rows file (headings: {', '.join(reader.fieldnames or ()) or 'none'})")
    out = []
    for n, r in enumerate(reader, 1):
        amount = cents(r.get("Amount"))
        if amount is None:
            raise ValueError(f"row {n}: the amount {r.get('Amount')!r} isn't a plain number")
        if amount:  # the budget service takes no $0 rows
            out.append({"description": " ".join((r.get("Description") or "").split()), "amount": amount,
                        "balance": cents(r.get("Running Bal."))})
    return out


ROWS_FILE = re.compile(r"-processing(-\d+)?\.csv$")
BALANCE_FILE = re.compile(r"-balance(-\d+)?\.csv$")


def page_balance(data: bytes) -> int:
    """A balance file (the bofa-processing flow: "Balance,As of" and one row; "-1,234.50" is dollars) -> cents.
    Anything else is a ValueError: no balance rather than a wrong one."""
    lines = [r for r in csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace"))) if r]
    if not lines or lines[0][:1] != ["Balance"]:
        raise ValueError("not a balance file")
    if len(lines) != 2:
        raise ValueError(f"a balance file has {len(lines) - 1} rows, not 1")
    c = cents(lines[1][0])
    if c is None:
        raise ValueError(f"the balance {lines[1][0]!r} isn't a plain amount")
    return c


def capture_pending(chromers: Chromers, budget: Budget, run: Run, flow: str, accounts: dict[str, str],
                    only: list[str] | None, poll: float) -> dict:
    """Step 4: never raises (bar Ctrl+C). -> {"ok", "stored": {account: rows}, "problems": [...], "no_balance":
    [...]}. ok is False if any account wasn't updated, and the problems say why. no_balance: accounts whose rows
    were sent with balance null, with why."""
    wanted = [accounts[a] for a in accounts if not only or any(w.lower() in a.lower() for w in only)]
    got, problems, no_balance = {}, [], []
    try:
        flow_run_id = chromers.start(flow, only)
        run.step(f"start flow {flow}", detail=f"run {flow_run_id}", flow_run=flow_run_id)
        try:
            flow_run = chromers.wait(flow_run_id, timeout=10 * 60, every=poll)
        except KeyboardInterrupt:
            try:
                chromers.call("flow.stop")
            except HostError:
                pass
            raise
        captured_at = datetime.now().astimezone().isoformat(timespec="seconds")
        if flow_run["status"] != "done":
            problems.append(f"flow {flow} {flow_run['status']}: {flow_run.get('error') or 'no reason given'}")
        # Two files an account, in the run's own list: its rows, then its page balance. Only that list is used,
        # so a balance from an earlier run is never picked up.
        balances = {}
        for f in flow_run.get("files") or []:
            account = account_of(f["name"], accounts)
            kind = "rows" if ROWS_FILE.search(f["name"]) else "balance" if BALANCE_FILE.search(f["name"]) else None
            if not account or not kind or account in (got if kind == "rows" else balances):
                continue
            try:
                data = chromers.fetch(f["download"])
                if kind == "rows":
                    got[account] = {"account": account, "captured_at": captured_at, "balance": None,
                                    "rows": pending_rows(data)}
                else:
                    balances[account] = page_balance(data)
            except (HostError, ValueError) as e:
                if kind == "rows":
                    problems.append(f"{account}: {e}")
                else:
                    balances[account] = f"{account}: {e}"
        for account, x in got.items():
            b = balances.get(account)
            x["balance"] = b if isinstance(b, int) else None  # null: the service uses the first row's, if any
            if x["balance"] is None:
                no_balance.append(b or f"{account}: no balance file")
        # An account without its rows file isn't sent at all: "rows": [] would say nothing is pending.
        problems += [f"{a}: not read" for a in wanted if a not in got and not any(p.startswith(a + ":") for p in problems)]
        stored = budget.pending(list(got.values())) if got else {}
    except HostError as e:
        problems.append(str(e))
        stored = {}
    ok = not problems
    detail = ", ".join(f"{a} {n}" for a, n in stored.items()) or "nothing sent"
    detail += "" if ok else "; NOT UPDATED: " + "; ".join(problems)
    detail += "; no page balance: " + "; ".join(no_balance) if no_balance and stored else ""
    run.step("pending rows", ok=ok, detail=detail)
    return {"ok": ok, "stored": stored, "problems": problems, "no_balance": no_balance if stored else []}


def bofa_rows(data: bytes) -> list[dict]:
    """A Bank of America export's transactions, read the way the budget service reads them (budget.py,
    parse_bofa_csv): date, description, amount and running balance, in cents. [] for anything else, such as
    the bank's one-sentence file for a period with no posted transactions."""
    rows = list(csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace"))))
    header = ["Date", "Description", "Amount", "Running Bal."]
    start = next((i for i, r in enumerate(rows) if [c.strip() for c in r[:4]] == header), None)
    if start is None:
        return []

    def cents(t):
        t = t.strip().replace(",", "").replace("$", "")
        return round(float(t) * 100) if t else None

    out = []
    for r in rows[start + 1:]:
        date, desc, amount, balance = (r + ["", "", "", ""])[:4]
        if not amount.strip():  # blank lines, "Beginning balance as of ..."
            continue
        try:
            out.append({"date": datetime.strptime(date.strip(), "%m/%d/%Y").date().isoformat(),
                        "description": " ".join(desc.split()), "amount": cents(amount), "balance": cents(balance)})
        except ValueError:
            continue
    return out


def oldest_first(files: list[tuple[str, str, bytes]]) -> list[tuple[str, str, bytes]]:
    """Each account's files by the earliest transaction date inside them; files with none (empty periods) last.
    File name and delivery order don't count."""
    def key(f):
        dates = [r["date"] for r in bofa_rows(f[2])]
        return (min(dates), max(dates)) if dates else ("9999", "9999")
    return sorted(files, key=key)


def follows_on(earlier: list[dict], later: list[dict]) -> bool:
    """The budget service's balance rule between two of an account's own files: they share a transaction, or the
    later one starts from the earlier one's closing balance."""
    if not earlier or not later:
        return False
    key = lambda r: (r["date"], r["description"], r["amount"], r["balance"])
    if {key(r) for r in earlier} & {key(r) for r in later}:
        return True
    first, last = later[0], earlier[-1]
    return None not in (first["balance"], first["amount"], last["balance"]) and \
        first["balance"] - first["amount"] == last["balance"]


def combine(parts: list[dict]) -> dict:
    """An account's files as one result (TaskDeck reads ok, status and message): refused if any file was, else
    stored (rows and new added up) if any file had transactions, else empty."""
    many = len(parts) > 1
    label = lambda x: f"{x['file']}: {x['message']}" if many else x["message"]
    bad = [x for x in parts if not x["ok"]]
    full = [x for x in parts if x["status"] != "empty"]
    if bad:
        status, ok, shown = "error", False, bad
    elif full:
        status, ok, shown = ("ok" if all(x["status"] == "ok" for x in full) else "stored"), True, full
    else:
        status, ok, shown = "empty", True, parts[:1]
    add = lambda k: sum(x[k] for x in full if isinstance(x.get(k), int)) if any(
        isinstance(x.get(k), int) for x in full) else None
    return {"ok": ok, "status": status, "message": "; ".join(label(x) for x in shown),
            "rows": add("rows"), "new": add("new"),
            # stored: a file with transactions was stored (only that settles an earlier refusal)
            "stored": any(x["status"] == "stored" for x in parts),
            "file": (bad or full or parts)[0]["file"], "files": parts}


def store(budget: Budget, run: Run, files: list[tuple[str, str, bytes]], dry_run: bool = False) -> dict:
    """Each file on its own batch (the budget service takes one file with transactions per account per batch):
    one refused file doesn't stop the rest. An account's files go oldest first. Returns account -> outcome.

    A dry run stores nothing, so a file that carries on from an earlier one of the same run (the current period
    after the closed statement) can't fit what's stored yet. When the budget service refuses it for its
    balance, it is checked here against that earlier file instead, by the service's own rule."""
    parts: dict[str, list[dict]] = {}
    previous: dict[str, tuple[str, list[dict]]] = {}  # account -> the last file with transactions that fitted
    for name, account, data in oldest_first(files):
        _, results = budget.upload([(name, account, data)], dry_run=dry_run)
        rows = bofa_rows(data)
        for r in results:
            x = {"file": r["name"], "status": r["status"], "ok": r["status"] in ("stored", "ok", "empty"),
                 "rows": r.get("rows"), "new": r.get("new"), "message": r["message"]}
            prev = previous.get(account)
            if (dry_run and not x["ok"] and prev and "already stored under" not in x["message"]
                    and follows_on(prev[1], rows)):
                x.update(status="ok", ok=True, rows=len(rows), new=None,
                         message=f"{len(rows)} rows; carries on from {prev[0]}, so it fits once that is stored "
                                 "(checked here: a dry run stores nothing for the budget service to check against)")
            if x["ok"] and rows:
                previous[account] = (r["name"], rows)
            run.step(f"{'check' if dry_run else 'store'} {r['name']}", ok=x["ok"], detail=f"{account}: {x['message']}")
            parts.setdefault(account, []).append(x)
    return {account: combine(p) for account, p in parts.items()}


def refused_files(x: dict) -> list[str]:
    """The files of a refused account in a run record: `files` now, a single `file` in older records."""
    return list(x.get("files") or ([x["file"]] if x.get("file") else []))


def finish_budget(cfg: dict, run: Run, pipeline: str, result: dict, dry_run: bool, sheet_mode: str | None) -> dict:
    """After storing: settle earlier refusals, divert on any open one, else the sheet step."""
    accounts = result["accounts"]
    refused = {a: {"files": [f["file"] for f in x["files"] if not f["ok"]], "message": x["message"]}
               for a, x in accounts.items() if not x["ok"]}
    result["refused"] = refused
    if dry_run:
        if refused:
            raise NeedsAttention("would be refused: " + "; ".join(f"{a}: {x['message']}" for a, x in refused.items()),
                                 result)
        return result
    for account, x in accounts.items():
        if x["ok"] and x["stored"]:  # an empty period stores nothing, so it proves nothing about a gap
            for cleared in runs.settle(pipeline, account, by=run.id):
                run.step("resolved an earlier run", detail=f"{cleared}: {account} is stored now")
    earlier = [r for r in runs.open_issues(pipeline) if r["id"] != run.id]
    if refused or earlier:
        why = [f"{a} refused: {x['message']}" for a, x in refused.items()]
        why += [f"{r['id']} still needs attention ({', '.join(r['open'])})" for r in earlier]
        run.step("update the budget sheet", ok=False, detail="skipped until resolved")
        raise NeedsAttention("; ".join(why) + ". Fill the gap, then: flow_maker retry "
                             + (run.id if refused else earlier[0]["id"]), result)
    mode = sheet_mode or cfg["pipelines"][pipeline].get("sheet", "preview")
    if mode != "skip":
        run.stage(run.stages, "Writing the budget sheet" if mode == "write" else "Working out the budget sheet")
    try:
        result["sheet"] = sheet.update_budget(cfg, run, mode)
    except sheet.SheetError as e:
        run.data["result"].update(result)  # what was stored and read still goes in the record and the alert
        raise PipelineError(f"the transactions are stored, but the sheet step failed: {e}") from None
    return result


def retry(cfg: dict, run: Run, record: str, sheet_mode: str | None = None, dry_run: bool = False) -> dict:
    """Send a run's refused files again (after the gap was filled), then carry on as the run would have."""
    old = next((r for r in runs.history(limit=500) if r["id"] == record), None)
    if not old:
        raise PipelineError(f"no run {record!r} (see: flow_maker runs)")
    pipeline = old["pipeline"]
    if (old.get("result") or {}).get("dry_run"):
        raise PipelineError(f"{record} was a dry run: it stored nothing, so there's nothing to retry. Run it for real.")
    left = {a: x for a, x in (old.get("result", {}).get("refused") or {}).items() if not x.get("resolved_by")}
    if not left:
        raise PipelineError(f"{record} has nothing left to retry (status {old['status']})")
    budget: Budget = client("budget", cfg["hosts"]["budget"])
    files = []
    for account, x in left.items():
        for name in refused_files(x):
            path = runs.HOME / "runs" / record / Path(name).name
            if not path.exists():
                raise PipelineError(f"{name} isn't kept in {record}'s folder")
            files.append((name, account, path.read_bytes()))
            run.keep(name, files[-1][2])
            run.step(f"retry {name}", detail=f"{account}, from {record}")
    result = {"retry_of": record, "dry_run": dry_run, "accounts": store(budget, run, files, dry_run)}
    return finish_budget(cfg, run, pipeline, result, dry_run, sheet_mode)


PIPELINES = {"bofa-to-budget": bofa_to_budget}


def run_pipeline(cfg: dict, name: str, echo=print, retry_of: str | None = None, **kw) -> dict:
    if retry_of:
        old = next((r for r in runs.history(limit=500) if r["id"] == retry_of), None)
        name = old["pipeline"] if old else (name or "retry")
    elif name not in PIPELINES:
        raise PipelineError(f"no pipeline {name!r} (have: {', '.join(PIPELINES)})")
    run = Run(name, echo=echo)
    try:
        result = retry(cfg, run, retry_of, **kw) if retry_of else PIPELINES[name](cfg, run, **kw)
    except NeedsAttention as e:
        run.step("needs attention", ok=False, detail=str(e))
        return run.finish(False, str(e), status="needs-attention", **e.result)
    except (PipelineError, HostError) as e:
        run.step("stopped", ok=False, detail=str(e))
        return run.finish(False, str(e))
    except BaseException as e:  # Ctrl+C or a bug: still leave a record
        run.finish(False, f"{type(e).__name__}: {e}")
        raise
    return run.finish(True, **result)

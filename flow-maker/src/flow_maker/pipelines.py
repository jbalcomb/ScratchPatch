"""Pipelines: steps across hosts, with the files passed along. Each takes (config, run) and returns its result.

bofa-to-budget
  1. start the Chromers flow (it signs in with the browser's saved password when needed)
  2. wait for it, then fetch every CSV it delivered
  3. send each account's file to the budget service on its own. A refused file (its balance check failed:
     usually days missing between downloads) doesn't hold back the others, but it diverts the run: status
     needs-attention, no sheet step, and the reason reported. Nothing is ever forced in. It stays open until
     that account is stored: `flow_maker retry RUN_ID` once the gap is filled, or any later run that stores it.
  4. the budget sheet: TaskDeck's Update budget, then (sheet = "write") Write to sheet. Skipped while any
     run needs attention.
"""

from __future__ import annotations

import re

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
            last = re.sub(r"^step \d+ ", "", step[len(name) + 1:].strip())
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
    budget: Budget = client("budget", cfg["hosts"]["budget"])
    accounts: dict[str, str] = spec["accounts"]

    count = len(only) if only else len(accounts)
    mode = sheet_mode or spec.get("sheet", "preview")
    run.stages = 1 + count + 1 + (0 if dry_run or mode == "skip" else 1)  # sign in, accounts, store, sheet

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
    seen = [a for _, a, _ in files]
    if len(set(seen)) != len(seen):
        raise PipelineError(f"two files for one account ({seen}); the flow's file names need checking")

    # 3. The budget service, one account at a time
    accounts_out = store(budget, run, [(name, account, data) for name, account, data in files], dry_run)
    result = {"flow_run": flow_run["id"], "dry_run": dry_run, "accounts": accounts_out}
    return finish_budget(cfg, run, "bofa-to-budget", result, dry_run, sheet_mode)


def store(budget: Budget, run: Run, files: list[tuple[str, str, bytes]], dry_run: bool = False) -> dict:
    """Each file on its own batch: one refused file doesn't stop the rest. Returns account -> outcome."""
    out = {}
    for name, account, data in files:
        _, results = budget.upload([(name, account, data)], dry_run=dry_run)
        for r in results:
            good = r["status"] in ("stored", "ok", "empty")
            run.step(f"{'check' if dry_run else 'store'} {r['name']}", ok=good, detail=f"{account}: {r['message']}")
            out[account] = {"file": r["name"], "status": r["status"], "ok": good, "rows": r.get("rows"),
                            "new": r.get("new"), "message": r["message"]}
    return out


def finish_budget(cfg: dict, run: Run, pipeline: str, result: dict, dry_run: bool, sheet_mode: str | None) -> dict:
    """After storing: settle earlier refusals, divert on any open one, else the sheet step."""
    accounts = result["accounts"]
    refused = {a: {k: x[k] for k in ("file", "message")} for a, x in accounts.items() if not x["ok"]}
    result["refused"] = refused
    if dry_run:
        if refused:
            raise NeedsAttention("would be refused: " + "; ".join(f"{a}: {x['message']}" for a, x in refused.items()),
                                 result)
        return result
    for account, x in accounts.items():
        if x["ok"]:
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
        raise PipelineError(f"the transactions are stored, but the sheet step failed: {e}") from None
    return result


def retry(cfg: dict, run: Run, record: str, sheet_mode: str | None = None, dry_run: bool = False) -> dict:
    """Send a run's refused files again (after the gap was filled), then carry on as the run would have."""
    old = next((r for r in runs.history(limit=500) if r["id"] == record), None)
    if not old:
        raise PipelineError(f"no run {record!r} (see: flow_maker runs)")
    pipeline = old["pipeline"]
    left = {a: x for a, x in (old.get("result", {}).get("refused") or {}).items() if not x.get("resolved_by")}
    if not left:
        raise PipelineError(f"{record} has nothing left to retry (status {old['status']})")
    budget: Budget = client("budget", cfg["hosts"]["budget"])
    files = []
    for account, x in left.items():
        path = runs.HOME / "runs" / record / Path(x["file"]).name
        if not path.exists():
            raise PipelineError(f"{x['file']} isn't kept in {record}'s folder")
        files.append((x["file"], account, path.read_bytes()))
        run.keep(x["file"], files[-1][2])
        run.step(f"retry {x['file']}", detail=f"{account}, from {record}")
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

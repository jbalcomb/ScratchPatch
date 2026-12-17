"""Pipelines: steps across hosts, with the files passed along. Each takes (config, run) and returns its result.

bofa-to-budget
  1. start the Chromers flow (it signs in with the browser's saved password when needed)
  2. wait for it, then fetch every CSV it delivered
  3. send them to the budget service as one batch: stored all together, or none (a balance check that fails
     stops it, and the reason is reported; nothing is forced)
"""

from __future__ import annotations

import re

from .hosts import Budget, Chromers, HostError, client
from .runs import Run


class PipelineError(RuntimeError):
    pass


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def account_of(file_name: str, accounts: dict[str, str]) -> str | None:
    """Which budget account a delivered file is, from the flow's account name in its file name
    ("2026-12-17-BofA-CH-Daily-2.csv" -> "BofA CH Daily" -> checking). The longest name wins."""
    name = _slug(file_name)
    hits = sorted((v for v in accounts if _slug(v) in name), key=len, reverse=True)
    return accounts[hits[0]] if hits else None


def bofa_to_budget(cfg: dict, run: Run, only: list[str] | None = None, dry_run: bool = False,
                   from_run: str | None = None, poll: float = 5) -> dict:
    spec = cfg["pipelines"]["bofa-to-budget"]
    chromers: Chromers = client("chromers", cfg["hosts"]["chromers"])
    budget: Budget = client("budget", cfg["hosts"]["budget"])
    accounts: dict[str, str] = spec["accounts"]

    # 1-2. The flow, or (from_run) the files of a run that already happened
    if from_run:
        flow_run = chromers.run(from_run)
        run.step("use an earlier flow run", detail=from_run)
    else:
        flow_run_id = chromers.start(spec["flow"], only)
        run.step(f"start flow {spec['flow']}", detail=f"run {flow_run_id}", flow_run=flow_run_id)
        try:
            flow_run = chromers.wait(flow_run_id, every=poll,
                                     on_change=lambda r: run.echo(f"   {spec['flow']}: {r['status']}"))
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

    # 3. The budget service
    ok, results = budget.upload(files, dry_run=dry_run)
    for r in results:
        run.step(f"{'check' if dry_run else 'store'} {r['name']}", ok=r["status"] in ("stored", "ok", "empty"),
                 detail=f"{r.get('account')}: {r['message']}")
    if not ok:
        bad = [f"{r['name']}: {r['message']}" for r in results if r["status"] == "error"]
        raise PipelineError("the budget service stored nothing: " + "; ".join(bad))
    return {"flow_run": flow_run["id"], "dry_run": dry_run,
            "accounts": {r.get("account"): {"status": r["status"], "rows": r.get("rows"), "new": r.get("new"),
                                            "message": r["message"]} for r in results}}


PIPELINES = {"bofa-to-budget": bofa_to_budget}


def run_pipeline(cfg: dict, name: str, echo=print, **kw) -> dict:
    if name not in PIPELINES:
        raise PipelineError(f"no pipeline {name!r} (have: {', '.join(PIPELINES)})")
    run = Run(name, echo=echo)
    try:
        result = PIPELINES[name](cfg, run, **kw)
    except (PipelineError, HostError) as e:
        run.step("stopped", ok=False, detail=str(e))
        return run.finish(False, str(e))
    except BaseException as e:  # Ctrl+C or a bug: still leave a record
        run.finish(False, f"{type(e).__name__}: {e}")
        raise
    return run.finish(True, **result)

"""Flow Maker command line.

    python -m flow_maker list [--json]              every flow, job and pipeline, on every host
    python -m flow_maker run bofa-to-budget         run a pipeline (--dry-run: check, store nothing)
    python -m flow_maker retry RUN_ID               send a run's refused files again, then carry on
    python -m flow_maker sheet [--write]            only the budget sheet step (default: preview, writes nothing)
    python -m flow_maker runs [PIPELINE]            past pipeline runs, newest first (--json, --limit N)
    python -m flow_maker show RUN_ID                one run, as JSON
"""

from __future__ import annotations

import argparse
import json
import re
import signal
import sys

from . import catalog, pipelines, runs
from .hosts import load_config


def stop_on_sigterm() -> None:
    """Treat SIGTERM like Ctrl+C. Home Runner stops a cancelled run with SIGTERM, and without this
    Python would die on the spot: the browser's flow would carry on and the run record would say running."""
    def handler(signum, frame):
        raise KeyboardInterrupt("stopped (SIGTERM)")
    signal.signal(signal.SIGTERM, handler)


def summary(r: dict) -> list[str]:
    """A run in a few lines for a phone notification (Home Runner sends the "Summary: " lines of a scheduled
    run). No balances, and no file names or screenshot addresses, which mean nothing there."""
    result = r.get("result") or {}
    out = []
    for account, x in (result.get("accounts") or {}).items():
        new = x.get("new")
        said = "refused" if not x["ok"] else "nothing new" if x["status"] == "empty" or new == 0 else \
            f"{new} new" if new else x["status"]
        out.append(f"{account.capitalize()}: {said}")
    out = [", ".join(out)] if out else []
    if r.get("error"):
        why = re.sub(r"\S+\.csv: ", "", r["error"].split(" Screenshot: ")[0])
        out.append(re.sub(r"-?\$[\d,.]*\d", "$…", re.sub(r"^flow \S+ failed: ", "", why)))
    pending = result.get("pending") or {}
    if pending and not pending.get("ok"):
        out.append("Pending rows not updated: " + re.sub(r"-?\$[\d,.]*\d", "$…", "; ".join(pending["problems"])))
    if pending.get("no_balance"):
        out.append("No bank balance with the pending rows: " + re.sub(r"-?\$?\d[\d,]*\.\d\d", "$…",
                                                                       "; ".join(pending["no_balance"])))
    sh = result.get("sheet") or {}
    if sh.get("title"):
        out.append(sh["title"] + (" (sheet written)" if sh.get("written") else " (sheet not written)"))
    return [" ".join(line.split()) for line in [*out, sh.get("warning"), sh.get("sheet")] if line]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="flow_maker", description="Pipelines across the tailnet's machines.")
    ap.add_argument("--config", help="flow-maker.toml (default: the one next to the code)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list", help="every flow, job and pipeline"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("run", help="run a pipeline")
    p.add_argument("pipeline")
    p.add_argument("--only", nargs="+", help="only the flow's values containing these words (e.g. one account)")
    p.add_argument("--dry-run", action="store_true", help="check the files with the budget service, store nothing")
    p.add_argument("--from-run", help="skip the browser: use the files of this earlier flow run")
    p.add_argument("--sheet", choices=("skip", "preview", "write"),
                   help="the budget sheet step (default: the pipeline's `sheet` in flow-maker.toml)")
    p.add_argument("--json", action="store_true", help="print the run record as JSON at the end")
    p = sub.add_parser("retry", help="send a run's refused files again (after filling the gap), then carry on")
    p.add_argument("id")
    p.add_argument("--sheet", choices=("skip", "preview", "write"))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("sheet", help="only the budget sheet step: TaskDeck's Update budget (--write: and Write to sheet)")
    p.add_argument("--write", action="store_true", help="also write the tabs (as TaskDeck's Write to sheet)")
    p = sub.add_parser("runs", help="past pipeline runs"); p.add_argument("pipeline", nargs="?")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--json", action="store_true", help="the run records, as a JSON list")
    p = sub.add_parser("show", help="one pipeline run"); p.add_argument("id")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)

    if a.cmd == "list":
        items = catalog.catalog(cfg)
        if a.json:
            print(json.dumps(items, indent=1))
            return 0
        for i in items:
            print(f"{i['kind']:<9} {i['name']:<22} {i['host']:<12} {i.get('title') or ''}")
            if i.get("delivers"): print(f"{'':<45}delivers: {i['delivers']}")
            if i.get("choices"): print(f"{'':<45}choices: {', '.join(i['choices'])}")
            if i.get("last_run"): print(f"{'':<45}last run: {i['last_run']['id']} {i['last_run']['status']}")
            if i.get("needs_attention"): print(f"{'':<45}NEEDS ATTENTION: {', '.join(i['needs_attention'])}")
            if i.get("error"): print(f"{'':<45}NOT AVAILABLE: {i['error']}")
        return 0
    if a.cmd in ("run", "retry"):
        if a.cmd == "run":
            r = pipelines.run_pipeline(cfg, a.pipeline, only=a.only, dry_run=a.dry_run, from_run=a.from_run,
                                       sheet_mode=a.sheet)
        else:
            r = pipelines.run_pipeline(cfg, None, retry_of=a.id, dry_run=a.dry_run, sheet_mode=a.sheet)
        if a.json:
            print(json.dumps(r, indent=1))
            return 0 if r["ok"] else 1
        for acct, x in r["result"].get("accounts", {}).items():
            print(f"{acct:<10} {'' if x['ok'] else 'REFUSED '}{x['message']}")
        sh = r["result"].get("sheet") or {}
        if sh.get("title"):
            print(f"Sheet: {sh['title']}{' (written)' if sh.get('written') else ' (preview only, not written)'}")
        if sh.get("warning"):
            print(f"       {sh['warning']}")
        for line in summary(r):
            print(f"Summary: {line}")
        if r["ok"]:
            print(f"Done in {r['seconds']}s. Record: {r['id']}")
        elif r["status"] == "needs-attention":
            print(f"Record: {r['id']}\nNEEDS ATTENTION: {r['error']}", file=sys.stderr)
        else:
            print(f"Record: {r['id']}\nStopped: {r['error']}", file=sys.stderr)
        return 0 if r["ok"] else 1
    if a.cmd == "sheet":
        from . import sheet
        run = runs.Run("budget-sheet")
        run.stages = 1
        run.stage(1, "Writing the budget sheet" if a.write else "Working out the budget sheet")
        try:
            out = sheet.update_budget(cfg, run, "write" if a.write else "preview")
        except sheet.SheetError as e:
            run.step("stopped", ok=False, detail=str(e))
            run.finish(False, str(e))
            print(f"Record: {run.id}\nStopped: {e}", file=sys.stderr)  # the reason last: Home Jobs lists that line
            return 1
        except BaseException as e:  # Ctrl+C or a bug: still leave a record
            run.finish(False, f"{type(e).__name__}: {e}")
            raise
        run.finish(True, **out)
        print(f"{out['title']}{' (written)' if out['written'] else ' (preview only, not written)'}")
        if out.get("warning"):
            print(out["warning"])
        print(f"Preview: {run.dir / 'budget-preview.txt'}\nSheet: {out['sheet']}\nRecord: {run.id}")
        return 0
    if a.cmd == "runs":
        if a.json:
            print(json.dumps(runs.history(a.pipeline, limit=a.limit), indent=1))
            return 0
        for r in runs.history(a.pipeline, limit=a.limit):
            print(f"{r['id']:<36} {r['status']:<15} {r['seconds']:>5}s  {r.get('error') or ''}")
        return 0
    if a.cmd == "show":
        hits = [r for r in runs.history(limit=10_000) if r["id"] == a.id]
        if not hits:
            print(f"no run {a.id}", file=sys.stderr)
            return 1
        print(json.dumps(hits[0], indent=1))
        return 0
    return 2


if __name__ == "__main__":
    stop_on_sigterm()
    try:
        sys.exit(main())
    except KeyboardInterrupt as e:
        print(f"Stopped: {e or 'Ctrl+C'}. The browser's flow was told to stop too.", file=sys.stderr)
        sys.exit(130)

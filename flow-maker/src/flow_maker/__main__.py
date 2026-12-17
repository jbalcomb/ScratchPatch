"""Flow Maker command line.

    python -m flow_maker list [--json]              every flow, job and pipeline, on every host
    python -m flow_maker run bofa-to-budget         run a pipeline (--dry-run: check, store nothing)
    python -m flow_maker runs [PIPELINE]            past pipeline runs, newest first
    python -m flow_maker show RUN_ID                one run, as JSON
"""

from __future__ import annotations

import argparse
import json
import sys

from . import catalog, pipelines, runs
from .hosts import load_config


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
    p.add_argument("--json", action="store_true", help="print the run record as JSON at the end")
    p = sub.add_parser("runs", help="past pipeline runs"); p.add_argument("pipeline", nargs="?")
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
            if i.get("error"): print(f"{'':<45}NOT AVAILABLE: {i['error']}")
        return 0
    if a.cmd == "run":
        r = pipelines.run_pipeline(cfg, a.pipeline, only=a.only, dry_run=a.dry_run, from_run=a.from_run)
        if a.json:
            print(json.dumps(r, indent=1))
        elif r["ok"]:
            for acct, x in r["result"].get("accounts", {}).items():
                print(f"{acct:<10} {x['message']}")
            print(f"Done in {r['seconds']}s. Record: {r['id']}")
        else:
            print(f"Stopped: {r['error']}\nRecord: {r['id']}", file=sys.stderr)
        return 0 if r["ok"] else 1
    if a.cmd == "runs":
        for r in runs.history(a.pipeline):
            print(f"{r['id']:<36} {r['status']:<8} {r['seconds']:>5}s  {r.get('error') or ''}")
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
    sys.exit(main())

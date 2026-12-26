"""A pipeline run's record: ~/flow-maker/runs/<pipeline>-<YYYYMMDD-HHMMSS>/run.json, plus the files it handled.

run.json is rewritten after every step, so a run that is killed still says how far it got.

Status: running, done, failed, or needs-attention: it finished, but the budget service refused an account's
file, and that stays open until the account is stored (by `flow_maker retry`, or by any later run storing
that account: the balance check accepting it means nothing is missing before it). A pipeline is clean only
when its last run is done and no run needs attention.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

HOME = Path(os.environ.get("FLOW_MAKER_HOME") or Path.home() / "flow-maker")


class Run:
    def __init__(self, pipeline: str, home: Path | None = None, echo=print):
        root = (home or HOME) / "runs"
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.dir = root / f"{pipeline}-{stamp}"
        while self.dir.exists():
            time.sleep(1)
            self.dir = root / f"{pipeline}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        self.dir.mkdir(mode=0o700)
        self.id = self.dir.name
        self.echo = echo
        self.started = time.time()
        self.stages = 0  # how many stages `stage` counts to; 0 = it reports nothing
        self._stage = None
        self.data = {"id": self.id, "pipeline": pipeline, "status": "running", "ok": False,
                     "started": datetime.now().isoformat(timespec="seconds"), "seconds": 0, "steps": [], "result": {}}
        self.save()

    def step(self, name: str, ok: bool = True, detail: str = "", **extra):
        self.data["steps"].append({"t": round(time.time() - self.started), "step": name, "ok": ok,
                                   "detail": detail, **extra})
        self.echo(f"{'ok ' if ok else 'FAILED '} {name}" + (f": {detail}" if detail else ""))
        self.save()

    def stage(self, number: int, text: str):
        """Where the run is now, in plain words: "[2/6] Downloading bills (account 1 of 3)". TaskDeck follows a
        run by its latest such line (jobs/home_runner/follow.py there), so keep the format."""
        if self.stages and (number, text) != self._stage:
            self._stage = (number, text)
            self.echo(f"[{number}/{self.stages}] {text}")

    def keep(self, name: str, data: bytes) -> Path:
        p = self.dir / Path(name).name
        p.write_bytes(data)
        os.chmod(p, 0o600)
        return p

    def finish(self, ok: bool, error: str | None = None, status: str | None = None, **result) -> dict:
        self.data.update(status=status or ("done" if ok else "failed"), ok=ok, error=error)
        self.data["result"].update(result)
        self.save()
        return self.data

    def save(self):
        self.data["seconds"] = round(time.time() - self.started)
        tmp = self.dir / "run.json.tmp"
        tmp.write_text(json.dumps(self.data, indent=1))
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.dir / "run.json")


def _write(path: Path, data: dict):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def open_issues(pipeline: str, home: Path | None = None) -> list[dict]:
    """Runs that need attention: each with the accounts still refused."""
    out = []
    for r in history(pipeline, limit=500, home=home):
        # A dry run stores nothing, so what it would refuse isn't open: a real run or retry finds out.
        if r.get("status") == "needs-attention" and not r.get("result", {}).get("dry_run"):
            left = {a: x for a, x in (r.get("result", {}).get("refused") or {}).items() if not x.get("resolved_by")}
            if left:
                out.append({**r, "open": left})
    return out


def settle(pipeline: str, account: str, by: str, home: Path | None = None) -> list[str]:
    """`account` was just stored (by run `by`): every earlier refusal of it is resolved. Returns the runs that
    no longer need attention."""
    cleared = []
    root = (home or HOME) / "runs"
    for r in open_issues(pipeline, home):
        if r["id"] == by or account not in r["open"]:
            continue
        path = root / r["id"] / "run.json"
        data = json.loads(path.read_text())
        data["result"]["refused"][account]["resolved_by"] = by
        if all(x.get("resolved_by") for x in data["result"]["refused"].values()):
            data.update(status="resolved", resolved_by=by)
            cleared.append(r["id"])
        _write(path, data)
    return cleared


def history(pipeline: str | None = None, limit: int = 20, home: Path | None = None) -> list[dict]:
    root = (home or HOME) / "runs"
    out = []
    for d in sorted(root.glob("*/run.json"), key=lambda p: p.parent.name[-15:], reverse=True):
        try:
            r = json.loads(d.read_text())
        except ValueError:
            continue
        if pipeline and r.get("pipeline") != pipeline:
            continue
        out.append(r)
        if len(out) >= limit:
            break
    return out

"""The budget sheet step: TaskDeck's Update budget job, run here without the app.

preview  read the sheet and the budget service, then work out TimeLine, Projected, ThisWeek, Reconcile and
         Savings, and write nothing. What TaskDeck would show is kept in the run's folder (budget-preview.txt).
write    the same, then Write to sheet: TaskDeck's own commit, which replaces those tabs (rows typed on
         TimeLine are kept, and it refuses if TimeLine changed since the preview).
skip     no sheet step.

The job is TaskDeck's own code, so the sheet comes out exactly as the phone's button makes it. It is loaded from
the main checkout (~/develai/ScratchPatch/taskdeck/src), not from the worktree Flow Maker runs in: a worktree's
copy only changes when its branch merges main, so a budget fix on main would miss the run. Set another folder with
FLOW_MAKER_TASKDECK_SRC, or taskdeck_src under [sheet]. The run's log and budget-preview.txt say which folder and
commit it used. Its Google sign-in needs the `rsa` package and the service account key.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TASKDECK_ENV = "FLOW_MAKER_TASKDECK_SRC"
DEFAULT_TASKDECK_SRC = "~/develai/ScratchPatch/taskdeck/src"
MODES = ("skip", "preview", "write")
DEFAULT_KEY = "~/.config/flow-maker/google-service-account.json"


class SheetError(RuntimeError):
    pass


def taskdeck_src(cfg: dict) -> Path:
    """Where TaskDeck's code is loaded from: FLOW_MAKER_TASKDECK_SRC, else [sheet] taskdeck_src, else the main
    checkout. Never quietly another copy: a folder without TaskDeck stops the step."""
    raw = os.environ.get(TASKDECK_ENV) or (cfg.get("sheet") or {}).get("taskdeck_src") or DEFAULT_TASKDECK_SRC
    path = Path(raw).expanduser().resolve()
    if not (path / "taskdeck" / "jobs" / "budget").is_dir():
        raise SheetError(f"no TaskDeck budget job in {path} (set {TASKDECK_ENV} or [sheet] taskdeck_src)")
    return path


def code_version(path: Path) -> str:
    """"<path> at <commit> on <branch> (<date>: <subject>)", and whether it has uncommitted changes."""
    def git(*args):
        return subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=15,
                              check=True).stdout.strip()
    try:
        commit, date, subject = git("log", "-1", "--format=%h%x09%cs%x09%s").split("\t", 2)
        branch = git("rev-parse", "--abbrev-ref", "HEAD")
        dirty = " with uncommitted changes" if git("status", "--porcelain", "--", ".") else ""
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return f"{path} (commit unknown: {type(e).__name__})"
    return f"{path} at {commit} on {branch} ({date}: {subject}){dirty}"


def _job(cfg: dict):
    src = str(taskdeck_src(cfg))
    where = getattr(sys.modules.get("taskdeck"), "__file__", None)
    if where and not str(Path(where).resolve()).startswith(src):  # Python would quietly keep using that copy
        raise SheetError(f"TaskDeck is already loaded from {Path(where).parent}, not {src}")
    if src not in sys.path:
        sys.path.insert(0, src)
    try:
        from taskdeck.jobs.budget import PLUGIN
    except ImportError as e:
        raise SheetError(f"can't load TaskDeck's budget job from {src}: {e}") from None
    return PLUGIN


def settings(cfg: dict) -> dict:
    """TaskDeck's settings for the job: its defaults, the budget service from [hosts.budget], the key file,
    and anything set in [sheet] (sheet_id, tab names)."""
    spec = dict(cfg.get("sheet") or {})
    spec.pop("taskdeck_src", None)
    key = Path(spec.pop("key_file", DEFAULT_KEY)).expanduser()
    try:
        key_text = key.read_text()
    except FileNotFoundError:
        raise SheetError(f"no Google service account key at {key} (see README: Setup on a machine)") from None
    return {**spec, "budget_url": cfg["hosts"]["budget"]["url"], "service_account_json": key_text}


def sheet_url(cfg: dict) -> str:
    sheet_id = (cfg.get("sheet") or {}).get("sheet_id") or _job(cfg).resolve_settings({})["sheet_id"]
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}"


def update_budget(cfg: dict, run, mode: str) -> dict:
    if mode not in MODES:
        raise SheetError(f"sheet mode {mode!r}: use one of {', '.join(MODES)}")
    if mode == "skip":
        run.step("update the budget sheet", detail="skipped (sheet = skip)")
        return {"mode": mode}
    job = _job(cfg)
    code = code_version(taskdeck_src(cfg))
    run.step("TaskDeck code", detail=code)
    s = settings(cfg)
    report = job.run({}, settings=s)
    if not report.ok:
        raise SheetError(f"Update budget: {report.error}")
    res = report.result
    run.keep("budget-preview.txt", "\n\n".join(x for x in (res.title, res.warning, res.text, f"TaskDeck code: {code}")
                                                if x).encode())
    run.step("update budget", detail=(res.title or "") + (f". {res.warning}" if res.warning else ""))
    out = {"mode": mode, "title": res.title, "warning": res.warning, "text": res.text, "written": False,
           "sheet": sheet_url(cfg), "taskdeck": code}
    if mode == "write":
        outcome = job.attempt_commit(res.payload, s)
        if not outcome.ok:
            raise SheetError(f"Write to sheet: {outcome.message}")
        run.step("write to sheet", detail=outcome.message)
        out.update(written=True, tabs=outcome.message)
    else:
        run.step("write to sheet", detail="not written (sheet = preview): see budget-preview.txt")
    return out

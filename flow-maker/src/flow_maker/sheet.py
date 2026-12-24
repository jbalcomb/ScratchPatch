"""The budget sheet step: TaskDeck's Update budget job, run here without the app.

preview  read the sheet and the budget service, then work out TimeLine, Projected, ThisWeek, Reconcile and
         Savings, and write nothing. What TaskDeck would show is kept in the run's folder (budget-preview.txt).
write    the same, then Write to sheet: TaskDeck's own commit, which replaces those tabs (rows typed on
         TimeLine are kept, and it refuses if TimeLine changed since the preview).
skip     no sheet step.

The job is TaskDeck's code from this repository (taskdeck/src), so the sheet comes out exactly as the
phone's button makes it. Its Google sign-in needs the `rsa` package and the service account key.
"""

from __future__ import annotations

import sys
from pathlib import Path

TASKDECK_SRC = Path(__file__).resolve().parents[3] / "taskdeck" / "src"
MODES = ("skip", "preview", "write")
DEFAULT_KEY = "~/.config/flow-maker/google-service-account.json"


class SheetError(RuntimeError):
    pass


def _job():
    if str(TASKDECK_SRC) not in sys.path:
        sys.path.insert(0, str(TASKDECK_SRC))
    try:
        from taskdeck.jobs.budget import PLUGIN
    except ImportError as e:
        raise SheetError(f"can't load TaskDeck's budget job from {TASKDECK_SRC}: {e}") from None
    return PLUGIN


def settings(cfg: dict) -> dict:
    """TaskDeck's settings for the job: its defaults, the budget service from [hosts.budget], the key file,
    and anything set in [sheet] (sheet_id, tab names)."""
    spec = dict(cfg.get("sheet") or {})
    key = Path(spec.pop("key_file", DEFAULT_KEY)).expanduser()
    try:
        key_text = key.read_text()
    except FileNotFoundError:
        raise SheetError(f"no Google service account key at {key} (see README: Setup on a machine)") from None
    return {**spec, "budget_url": cfg["hosts"]["budget"]["url"], "service_account_json": key_text}


def sheet_url(cfg: dict) -> str:
    sheet_id = (cfg.get("sheet") or {}).get("sheet_id") or _job().resolve_settings({})["sheet_id"]
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}"


def update_budget(cfg: dict, run, mode: str) -> dict:
    if mode not in MODES:
        raise SheetError(f"sheet mode {mode!r}: use one of {', '.join(MODES)}")
    if mode == "skip":
        run.step("update the budget sheet", detail="skipped (sheet = skip)")
        return {"mode": mode}
    job = _job()
    s = settings(cfg)
    report = job.run({}, settings=s)
    if not report.ok:
        raise SheetError(f"Update budget: {report.error}")
    res = report.result
    run.keep("budget-preview.txt", "\n\n".join(x for x in (res.title, res.warning, res.text) if x).encode())
    run.step("update budget", detail=(res.title or "") + (f". {res.warning}" if res.warning else ""))
    out = {"mode": mode, "title": res.title, "warning": res.warning, "text": res.text, "written": False,
           "sheet": sheet_url(cfg)}
    if mode == "write":
        outcome = job.attempt_commit(res.payload, s)
        if not outcome.ok:
            raise SheetError(f"Write to sheet: {outcome.message}")
        run.step("write to sheet", detail=outcome.message)
        out.update(written=True, tabs=outcome.message)
    else:
        run.step("write to sheet", detail="not written (sheet = preview): see budget-preview.txt")
    return out

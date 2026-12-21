"""Reconcile the Daily Log sheet: preview the clean-up of the Database tab, then apply it (after a
backup copy), and rebuild the Estimated tab from it (see estimate.py)."""

from __future__ import annotations

import hashlib
import json
import time

from taskdeck.core import JobPlugin, Pipeline, Result, Stage, StepError, step
from taskdeck.shared.google import GoogleError

from . import checks, estimate, reconcile, sheets
from .record import num
from .config import SETTINGS


def fingerprint(values) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()


@step(Stage.EXECUTE, name="read sheet")
def read_sheet(ctx):
    ctx["values"] = sheets.read_checked(sheets.make_backend(ctx.settings))


@step(Stage.EXECUTE, name="plan clean-up")
def make_plan(ctx):
    ctx["plan"] = reconcile.plan(ctx["values"])
    ctx["estimated"] = estimate.build(ctx["values"][0], ctx["plan"].rows)


@step(Stage.PRESENT)
def preview(ctx):
    plan, est, values = ctx["plan"], ctx["estimated"], ctx["values"]
    lines = [f"• {c}" for c in plan.changes] or ["Nothing to fix: one row per date, in order, no blank rows."]
    remarks = (plan.remarks + estimate.suspect_miles(values[1:]) + estimate.suspect_active_hours(values[0], values[1:])
               + checks.sheet_issues(values, reconcile.parse_date, num(ctx.settings.get("car_mpg"))))
    if remarks:
        lines += ["", "Check by hand (“-” = known missing):"]
        lines += [f"• {r}" for r in remarks]
    lines += ["", f"“{estimate.TAB}” tab: {est.count} value{'s' * (est.count != 1)} estimated on {est.days} "
                  f"day{'s' * (est.days != 1)}, shown in grey italics. The Database tab is not changed by this."]
    lines += [f"• {line}" for line in est.how.lines()]
    title = (f"{len(plan.changes)} fix{'es' * (len(plan.changes) != 1)} to apply" if plan.changed
             else "The Database tab is tidy")
    ctx.result = Result(
        title=title, text="\n".join(lines),
        payload={"rows": plan.rows if plan.changed else None, "span": plan.span, "width": plan.width,
                 "fingerprint": fingerprint(values), "estimated": est.rows, "marks": est.marks},
    )


class ReconcileSheet(JobPlugin):
    id = "daily_log_reconcile"
    title = sheets.RECONCILE_TITLE
    description = ("Find blank rows, duplicate dates and rows out of order in the Daily Log sheet's Database tab, fix "
                   "them, and rebuild the Estimated tab.")
    category = "Work"
    icon = "CLEANING_SERVICES_OUTLINED"
    tags = ("instacart", "google sheets", "duplicates", "tidy", "clean up", "reconcile", "log")
    settings_from = "daily_log"
    run_label = "Check sheet"
    commit_label = "Update sheet"
    committed_label = "Updated"

    settings = SETTINGS

    def check_ready(self, settings):
        return super().check_ready(settings) + sheets.setup_problems(settings)

    def build_pipeline(self):
        return Pipeline([read_sheet, make_plan, preview])

    def commit(self, payload, settings):
        backend = sheets.make_backend(settings)
        values = sheets.read_checked(backend)
        if fingerprint(values) != payload["fingerprint"]:
            raise StepError("The sheet changed since the check. Tap Check sheet again.")
        done = []
        rows = payload["rows"]
        if rows is not None:
            name = time.strftime("Backup %Y-%m-%d %H.%M")
            backend.backup(name)
            blank = [""] * payload["width"]
            # Rewrite rows 2..span: the tidy rows, then blanks for the rows no longer used.
            backend.write(2, [list(r) + [""] * (payload["width"] - len(r)) for r in rows]
                          + [blank] * (payload["span"] - 1 - len(rows)))
            done.append(f"Database tidied (the old version is in the tab “{name}”)")
        try:
            backend.replace_tab(estimate.TAB, payload["estimated"], [tuple(m) for m in payload["marks"]], estimate.NOTE)
        except GoogleError as exc:
            raise StepError(". ".join(done + [f"Couldn't update the {estimate.TAB} tab: {exc}"])) from None
        return ". ".join(done + [f"{estimate.TAB} tab updated"])


PLUGIN = ReconcileSheet()

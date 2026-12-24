"""Bank → Budget: start Flow Maker's bofa-to-budget pipeline through Home Runner.

The browser on the Chromers laptop signs in to the bank and downloads every account, the budget
service stores the new transactions, and TaskDeck's Update budget works out the sheet (and writes it, if
asked). The first button only looks: how the last run went, and whether one is already going. The second
starts it, and the screen then follows it to the end. Opening the tile during a run follows it too.
"""

import re
from functools import partial

from taskdeck.core import Field, Follow, JobPlugin, Pipeline, Result, Stage, StepError, step

from . import client, follow
from .config import SETTINGS, SETTINGS_ACTIONS, SETTINGS_JOB, url_problems
from .status_job import online_problems, status_line

JOB, LAST_JOB = "bank-to-budget", "bank-to-budget-last"
PREVIEW, WRITE = "Preview only (write nothing)", "Write to sheet"
SHEET_MODES = {PREVIEW: "preview", WRITE: "write"}


@step(Stage.EXECUTE, name="ask Home Runner")
def fetch(ctx):
    ctx["last"] = (client.run_quick(ctx.settings, LAST_JOB) or [None])[0]
    ctx["active"] = active_run(ctx.settings)


@step(Stage.PRESENT)
def preview(ctx):
    last, active, mode = ctx["last"], ctx["active"], ctx["sheet"]
    rows = last_run_rows(last) if last else [("Last run", "none yet")]
    rows.append(("Will run", "Flow Maker has the Chromers browser sign in to the bank and download every account "
                             "(about 4 min), the budget service stores what's new, then the sheet is "
                             + ("written" if SHEET_MODES[mode] == "write" else "worked out but not written")))
    warning = None
    if active:
        warning = f"A bank run is already {status_line(active)} (run #{active['id']}). Open this tile again to follow it."
    elif last and last.get("status") == "needs-attention":
        warning = "The last run needs attention: an account was refused. A new run that stores it clears that."
    ctx.result = Result(title="Bank → Budget", rows=rows, warning=warning,
                        payload=None if active else {"sheet": SHEET_MODES[mode]})


def last_run_rows(last):
    rows = [("Last run", f"{last.get('status')}, {(last.get('started') or '?')[:16].replace('T', ' ')}"
                         f" ({last.get('seconds', 0)} s)")]
    result = last.get("result") or {}
    for account, x in (result.get("accounts") or {}).items():
        rows.append((account.capitalize(), ("" if x.get("ok", x.get("status") in ("stored", "ok", "empty")) else "REFUSED: ")
                     + (x.get("message") or x.get("status") or "")))
    sheet = result.get("sheet") or {}
    if sheet.get("title"):
        rows.append(("Sheet", sheet["title"] + (" (written)" if sheet.get("written") else " (preview, not written)")))
    if sheet.get("warning"):
        rows.append(("Sheet warning", sheet["warning"]))
    if last.get("error"):
        rows.append(("Stopped", last["error"]))
    return rows


def active_run(settings):
    runs = client.call(settings, "GET", "/runs?limit=20")
    return next((r for r in runs if r.get("job") == JOB and r.get("status") in client.ACTIVE), None)


class BankToBudget(JobPlugin):
    id = "bank_to_budget"
    title = "Bank → Budget"
    description = ("Have Flow Maker download every bank account, store the new transactions in the budget "
                   "service, and update the budget sheet.")
    category = "Money"
    icon = "ACCOUNT_BALANCE_OUTLINED"
    tags = ("bank", "budget", "transactions", "download", "sheet", "flow maker", "chromers", "home runner")
    fields = (Field.choice("sheet", "Budget sheet", tuple(SHEET_MODES)),)
    settings = SETTINGS
    settings_from = SETTINGS_JOB
    settings_actions = SETTINGS_ACTIONS
    run_label = "Check"
    commit_label = "Start bank run"
    committed_label = "Started"

    def check_ready(self, settings):
        return super().check_ready(settings) + url_problems(settings)

    def check_ready_online(self, settings):
        return online_problems(settings)

    def build_pipeline(self):
        return Pipeline([fetch, preview])

    def commit(self, payload, settings):
        # Asked again, not taken from the preview: two taps must never mean two bank sign-ins.
        active = active_run(settings)
        if active:
            raise StepError(f"A bank run is already {status_line(active)} (run #{active['id']}).")
        return followed(client.start(settings, JOB, {"sheet": payload["sheet"]}), settings)

    def resume(self, settings):
        active = active_run(settings)
        return followed(active, settings) if active else None


def followed(run, settings):
    return Follow(f"Bank run #{run['id']}", partial(follow.follow, settings=settings, run_id=run["id"], outcome=outcome),
                  message=f"Bank run #{run['id']} started.")


def outcome(settings, run, stopped_at):
    """How a finished run went, in a few lines, from Flow Maker's record of it."""
    records = client.run_quick(settings, LAST_JOB) or []
    record = next((r for r in records if r.get("id") == follow.record_id(run)), None)
    if record is None:
        return ""
    result = record.get("result") or {}
    # What was stored comes from the steps, written as they happen: a run that stops later has no result.
    stored = [s for s in record.get("steps") or [] if str(s.get("step", "")).startswith("store ")]
    lines = [": ".join(row) for row in last_run_rows({**record, "error": None})[1:]]
    if run["status"] == "succeeded":
        return "\n".join(lines)
    if record.get("status") == "needs-attention":
        return "\n".join(["Needs attention: " + (record.get("error") or ""), *lines])
    if run["status"] == "failed":
        why = (record.get("error") or "no reason given").split(" Screenshot: ")[0]
        why = re.sub(r"^flow \S+ failed: ", "", why)  # which flow means nothing on the phone
        lines.insert(0, (f"Stopped at “{stopped_at}”. " if stopped_at else "") + why)
    if stored and not result.get("accounts"):
        lines += [("Stored " if s.get("ok") else "Refused ") + (s.get("detail") or "") for s in stored]
    elif not stored and not stopped_at.startswith("Storing"):  # mid-upload it can't be known
        lines.append("Nothing was stored.")
    return "\n".join(lines)


PLUGIN = BankToBudget()

"""Bank → Budget: Flow Maker's bofa-to-budget pipeline, through Home Runner, in two buttons.

Get bank data: the browser on the Chromers laptop signs in to the bank and downloads every account, the budget
service stores the new transactions, and TaskDeck's Update budget works out the sheet without writing it. The
screen follows the run, then shows that budget. Write to sheet: writes it, without going back to the bank.
Opening the tile shows a run that is going, or the last one, still ready to write if it hasn't been.
"""

import re
from functools import partial

from taskdeck.core import Follow, JobPlugin, Pipeline, Result, Stage, StepError, Task, step

from . import client, follow
from .config import SETTINGS, SETTINGS_ACTIONS, SETTINGS_JOB, url_problems
from .status_job import online_problems, status_line

BANK, LAST_BANK = "bank-to-budget", "bank-to-budget-last"
WRITE, LAST_WRITE = "budget-sheet-write", "budget-sheet-last"
TITLES = {BANK: "Bank run", WRITE: "Budget sheet"}
FILE_NAME = re.compile(r"\S+\.csv: ")


@step(Stage.EXECUTE, name="start the bank run")
def get_bank_data(ctx):
    # A run that is already going is followed instead: two taps must never mean two bank sign-ins.
    ctx["run"] = active_run(ctx.settings) or client.start(ctx.settings, BANK, {"sheet": "preview"})


@step(Stage.PRESENT, name="show it live")
def show_live(ctx):
    going = followed(ctx["run"], ctx.settings)
    start = ctx.services.get("start_task")
    if start:  # in the app: a background task, live on this screen and in the notification
        start(going.title, going.work)
        return
    task = Task(0, going.title, BankToBudget.id)  # no app (tests, scripts): wait for it here
    message = going.work(task)
    ctx.result = task.result or Result(text=message)


def active_run(settings):
    runs = client.call(settings, "GET", "/runs?limit=20")
    return next((r for r in runs if r.get("job") in TITLES and r.get("status") in client.ACTIVE), None)


def followed(run, settings):
    ending = bank_outcome if run["job"] == BANK else write_outcome
    return Follow(f"{TITLES[run['job']]} #{run['id']}",
                  partial(follow.follow, settings=settings, run_id=run["id"], outcome=ending),
                  message=f"{TITLES[run['job']]} #{run['id']} started.")


def last_bank_run(settings):
    """Flow Maker's record of the latest bank run; dry runs, which store nothing, don't count."""
    return next((r for r in client.run_quick(settings, LAST_BANK) or [] if not (r.get("result") or {}).get("dry_run")),
                None)


def written_since(settings, record):
    """Whether the sheet has been written from this tile after that bank run."""
    return any((r.get("result") or {}).get("written") and r["started"] >= record["started"]
               for r in client.run_quick(settings, LAST_WRITE) or [])


# ---- what a run's record says ------------------------------------------------------------------

def account_line(x):
    """One account's outcome in a few words."""
    message = FILE_NAME.sub("", x.get("message") or x.get("status") or "")
    if not x.get("ok", x.get("status") in ("stored", "ok", "empty")):
        return "REFUSED: " + message
    if x.get("status") == "empty" or x.get("new") == 0:
        return "nothing new"
    return f"{x['new']} new transaction{'s' * (x['new'] != 1)}" if x.get("new") else message


def account_rows(record):
    return [(account.capitalize(), account_line(x))
            for account, x in ((record.get("result") or {}).get("accounts") or {}).items()]


def as_result(record, written):
    """How a bank run went, with the budget it worked out; ready to write unless that's done."""
    sheet = (record.get("result") or {}).get("sheet") or {}
    worked_out = record.get("status") == "done" and bool(sheet.get("title"))
    rows = [("Bank run", f"{record.get('status')}, {(record.get('started') or '?')[:16].replace('T', ' ')}"),
            *account_rows(record)]
    if worked_out:
        rows.append(("Sheet", "written" if written else "not written yet"))
    warnings = [sheet.get("warning"), why(record)]
    return Result(title=sheet.get("title") or "The last bank run", rows=rows, text=sheet.get("text"),
                  warning="\n".join(filter(None, warnings)) or None,
                  payload={"record": record["id"]} if worked_out and not written else None)


def why(record):
    """Why a run stopped, without the parts that mean nothing on the phone."""
    text = (record.get("error") or "").split(" Screenshot: ")[0]
    return re.sub(r"^flow \S+ failed: ", "", text)


def find_record(settings, run, job):
    return next((r for r in client.run_quick(settings, job) or [] if r.get("id") == follow.record_id(run)), None)


def bank_outcome(settings, run, stopped_at):
    """How a bank run ended: the budget to look over, or where and why it stopped and what was stored."""
    record = find_record(settings, run, LAST_BANK)
    if record is None:
        return ""
    if run["status"] == "succeeded":
        return as_result(record, bool(((record.get("result") or {}).get("sheet") or {}).get("written")))
    lines = [": ".join(row) for row in account_rows(record)]
    if record.get("status") == "needs-attention":
        return "\n".join(["Needs attention: " + FILE_NAME.sub("", why(record)), *lines])
    if run["status"] == "failed":
        lines.insert(0, (f"Stopped at “{stopped_at}”. " if stopped_at else "") + (why(record) or "no reason given"))
    # What was stored comes from the steps, written as they happen: a run that stops later has no result.
    stored = [s for s in record.get("steps") or [] if str(s.get("step", "")).startswith("store ")]
    if stored and not (record.get("result") or {}).get("accounts"):
        lines += [("Stored " if s.get("ok") else "Refused ") + (s.get("detail") or "") for s in stored]
    elif not stored and not stopped_at.startswith("Storing"):  # mid-upload it can't be known
        lines.append("Nothing was stored.")
    return "\n".join(lines)


def write_outcome(settings, run, stopped_at):
    record = find_record(settings, run, LAST_WRITE) or {}
    result = record.get("result") or {}
    if run["status"] == "succeeded":
        return "\n".join(filter(None, ["Written to the sheet. " + (result.get("title") or ""), result.get("warning")]))
    return (record.get("error") or "The sheet wasn't written.") + "\nOpen this tile again to retry."


class BankToBudget(JobPlugin):
    id = "bank_to_budget"
    title = "Bank → Budget"
    description = ("Get bank data: Flow Maker downloads every bank account (about 4 min), the budget service stores "
                   "what's new, and you see the updated budget. Write to sheet puts it in the budget sheet.")
    category = "Money"
    icon = "ACCOUNT_BALANCE_OUTLINED"
    tags = ("bank", "budget", "transactions", "download", "sheet", "flow maker", "chromers", "home runner")
    settings = SETTINGS
    settings_from = SETTINGS_JOB
    settings_actions = SETTINGS_ACTIONS
    run_label = "Get bank data"
    commit_label = "Write to sheet"
    committed_label = "Started"

    def check_ready(self, settings):
        return super().check_ready(settings) + url_problems(settings)

    def check_ready_online(self, settings):
        return online_problems(settings)

    def build_pipeline(self):
        return Pipeline([get_bank_data, show_live])

    def commit(self, payload, settings):
        # Asked again, not taken from the screen, which may have been open for days.
        active = active_run(settings)
        if active:
            raise StepError(f"{TITLES[active['job']]} #{active['id']} is {status_line(active)}. Nothing was written: "
                            "try again when it's done.")
        if (last_bank_run(settings) or {}).get("id") != payload["record"]:
            raise StepError("There has been another bank run since this one. Nothing was written: open this tile "
                            "again to see the latest budget.")
        return followed(client.start(settings, WRITE, {}), settings)

    def resume(self, settings):
        active = active_run(settings)
        if active:
            return followed(active, settings)
        record = last_bank_run(settings)
        if record is None:
            return None
        written = bool(((record.get("result") or {}).get("sheet") or {}).get("written")) or written_since(settings, record)
        return as_result(record, written)


PLUGIN = BankToBudget()

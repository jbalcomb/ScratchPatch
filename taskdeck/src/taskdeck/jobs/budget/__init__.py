"""The budget job: the SnapShot tab of the budget sheet against the bank transactions the budget service on
the AI Workstation collects (see docs/jobs/budget.md)."""

from __future__ import annotations

import dataclasses
from collections import Counter
from datetime import date, timedelta

from taskdeck.core import (
    JobPlugin, Pipeline, Problem, Result, Stage, StepError, step,
)

from . import cashbook, cashreceipts, data, ledger, reconcile, savings, sheets, splits, thisweek, timeline, upload
from .config import SETTINGS

# The tabs the job writes (settings key -> default name). It alone writes ThisWeek and Reconcile; TimeLine is
# shared with you (rows you type there are kept), and Projected follows TimeLine.
TABS = {"timeline_tab": "TimeLine", "projected_tab": "Projected", "thisweek_tab": "ThisWeek",
        "reconcile_tab": "Reconcile (auto)", "savings_tab": "Savings"}
OWN_TABS = ("thisweek_tab", "reconcile_tab")
HISTORY_MONTHS = 4  # the TimeLine window (3 months) plus a month, to tell repeats from one-offs


@step(Stage.EXECUTE, name="read the sheet's SnapShot, Exceptions, Cash, TimeLine and Savings tabs and the bank "
                          "transactions")
def load(ctx):
    """The budget list, exceptions, cash entries and TimeLine rows from the sheet, and a few months of
    transactions from the budget service. Cash tab and TimeLine rows the bank (or the Cash tab) now covers are
    dropped; the rest count like bank transactions (see ledger)."""
    items = ctx["items"] = sheets.read_items(ctx.settings)
    ctx["exceptions"] = sheets.read_exceptions(ctx.settings)
    cash_values = sheets.read_cash_values(ctx.settings)
    ctx["cash"] = cash_plan(ctx.settings, cash_values)
    cash = cashbook.parse(cashreceipts.apply(cash_values, ctx["cash"]))
    ctx["cash_read"] = [list(r) for r in cash_values]  # the tab as read, to check before writing
    typed = sheets.read_timeline(ctx.settings, {i.name for i in items})
    ctx["plan"] = sheets.read_savings(ctx.settings)
    since = data.add_months(date.today(), -HISTORY_MONTHS)
    feed = data.fetch(ctx.settings.get("budget_url"), since)
    if feed.through is None:
        raise StepError("The budget service has no transactions yet. Upload a bank export first.")
    added = ledger.merge(feed.txns, cash, typed, ledger.window_start(date.today()), feed.pending, feed.captured)
    ctx["feed"] = data.with_cash(feed, added)
    ctx["split"] = split_charges(ctx.settings, ctx)
    ctx["timeline_read"] = ledger.keys(typed)
    ctx["typed_kept"] = ledger.keys([t for t in added if t.source == data.TIMELINE])
    ctx["pending_check"] = pending_check(feed, added)


def split_charges(settings, ctx) -> list[str]:
    """photo-ocr's receipts split by line, applied to the feed's charges; what was split, for the preview."""
    url = (settings.get("photo_ocr_url") or "").strip()
    if not url:
        return []
    found, problem = splits.fetch(url)
    if problem:
        ctx["split_problem"] = problem
        return []
    parts, lines = splits.apply(ctx["feed"].txns, found)
    ctx["feed"] = dataclasses.replace(ctx["feed"], split=parts)
    return lines


def pending_check(feed: data.Feed, added) -> list[str]:
    """Each account whose balance on the bank's page, when its pending rows were captured, isn't its last
    exported balance plus the pending rows still held: some posted transaction is missing, or a pending one."""
    out = []
    for account, c in sorted(feed.captured.items()):
        last = feed.balances.get(account)
        if c.balance is None or last is None or c.at.date() < last[1]:
            continue  # the export is newer than the capture: the page's balance is out of date
        held = sum(t.amount for t in added if t.source == data.PENDING and t.account == account)
        books = last[0] + held
        if books != c.balance:
            out.append(f"{data.ACCOUNT_LABELS[account]}: the bank showed {data.money(c.balance)} on "
                       f"{data.md(c.at.date())} {c.at:%H:%M}; the export through {data.md(last[1])} plus pending "
                       f"gives {data.money(books)} ({data.money(abs(books - c.balance))} "
                       f"{'more' if books > c.balance else 'less'}).")
    return out


def cash_plan(settings, values) -> cashreceipts.Plan:
    """photo-ocr's Paid cash receipts not on the Cash tab yet, and the cash reconciliations they change."""
    url = (settings.get("photo_ocr_url") or "").strip()
    if not url:
        return cashreceipts.Plan()
    receipts, problem = cashreceipts.fetch(url)
    if problem:
        return cashreceipts.Plan(problem=problem)
    new = [r for r in receipts if r.id not in cashreceipts.known_ids(values)]
    lines, names = cashreceipts.categories(data.service_url(settings.get("budget_url")),
                                           [r.store for r in new]) if new else ([], [])
    ids = [r.id for r in new]
    return cashreceipts.plan(values, receipts, dict(zip(ids, lines)), dict(zip(ids, names)))


@step(Stage.EXECUTE, name="reconcile, project and lay out the week")
def update(ctx):
    """Everything from the one snapshot of the data: TimeLine and Projected, ThisWeek, and every month in the
    TimeLine window reconciled against SnapShot."""
    feed, items, rows, today = ctx["feed"], ctx["items"], ctx["exceptions"], date.today()
    start = ledger.window_start(today)
    ctx["timeline"] = timeline.build(items, feed, rows=rows, start=start)
    ctx["week"] = thisweek.build(items, feed, today, rows)
    ctx["savings"] = savings.build(items, feed, ctx["plan"], today)
    months, m = [], min(start, feed.through.replace(day=1))
    while m <= feed.through.replace(day=1):
        months.append(m)
        m = data.add_months(m, 1)
    ctx["reports"] = [reconcile.reconcile(items, feed.counted_by_line(), m, rows) for m in months]


@step(Stage.PRESENT)
def show(ctx):
    tl, tw, reports, saved = ctx["timeline"], ctx["week"], ctx["reports"], ctx["savings"]
    latest = reports[-1]
    soon = {a: r for a, r in tl.first_negative().items()
            if r.date <= tw.start + timedelta(days=7 * (1 + thisweek.WEEKS_AFTER))}
    warnings, cash = [], ctx["cash"]
    if cash.problem:
        warnings.append(cash.problem)
    warnings += ctx.get("pending_check") or []
    if ctx.get("split_problem"):
        warnings.append(ctx["split_problem"])
    if latest.missing:
        warnings.append(f"Missing in {latest.month:%B}: {', '.join(l.name for l in latest.missing)}.")
    for u in tw.upcoming:
        if u.after < 0:
            warnings.append(f"{u.item.name} ({data.money(u.item.amount)}) due {data.md(u.due)}: "
                            f"{data.ACCOUNT_LABELS[u.account]} will be {data.money(-u.after)} short.")
    if soon:
        warnings.append("Goes negative: " + ", ".join(f"{data.ACCOUNT_LABELS[a]} on {data.md(r.date)}"
                                                      for a, r in soon.items()) + ".")
    rows = timeline.timeline_rows(tl)
    lost = Counter(ctx["typed_kept"]) - Counter(ledger.row_keys(rows))
    if lost:  # never write TimeLine without a row typed there that nothing replaced
        raise StepError("Rows typed on TimeLine would be lost (" + ", ".join(sorted(lost)) + "). Nothing was "
                        "written: tell Claude.")
    ctx.result = Result(
        title=f"Budget updated from bank data through {data.md(tl.through)}",
        text="\n\n".join(([f"CASH RECEIPTS TO ADD TO THE {sheets.cash_tab(ctx.settings).upper()} TAB\n"
                            + "\n".join(cash.lines)] if cash.changes else [])
                          + (["CHARGES SPLIT BY THEIR RECEIPTS\n" + "\n".join(ctx["split"])] if ctx.get("split") else [])
                          + [thisweek.as_text(tw), "SAVINGS\n" + savings.as_text(saved),
                           "BALANCES\n" + timeline.as_text(tl),
                           f"{latest.month:%B %Y} AGAINST SNAPSHOT\n" + reconcile.as_text(latest)]),
        warning=" ".join(warnings) or None,
        payload={"tabs": {"timeline_tab": rows, "projected_tab": timeline.projected_rows(tl),
                          "thisweek_tab": thisweek.as_rows(tw), "reconcile_tab": reconcile.as_rows_by_month(reports),
                          "savings_tab": savings.as_rows(saved)},
                 "through": tl.through.isoformat(), "timeline_read": ctx["timeline_read"],
                 **({"cash": {"read": ctx["cash_read"], "add": cash.add,
                              "fixes": [vars(f) for f in cash.fixes]}} if cash.changes else {})},
    )


class UpdateBudget(JobPlugin):
    # The id is the one the first budget job had, so the settings already saved on the phone stay.
    id = "budget_reconcile"
    title = "Update budget"
    description = ("Reconcile the bank transactions and update the whole budget sheet: TimeLine, Projected, "
                   "ThisWeek, Reconcile (every month, with a Month column to filter by) and Savings.")
    icon = "FACT_CHECK_OUTLINED"
    tags = ("budget", "bills", "bank", "reconcile", "timeline", "forecast", "balance", "week", "wednesday",
            "snapshot", "google sheets", "money")
    run_label = "Update budget"
    category = "Money"
    settings = SETTINGS
    commit_label = "Write to sheet"
    committed_label = "Written"

    def build_pipeline(self):
        return Pipeline([load, update, show])

    def check_ready(self, settings):
        return super().check_ready(settings) + sheets.setup_problems(settings)

    def clean_settings(self, values):
        return {**values, "budget_url": data.tidy_url(values.get("budget_url") or "")}

    def check_ready_online(self, settings):
        """Both halves, each reported: the budget service (the address that answers is saved in place of a
        wrong one) and the budget sheet's SnapShot tab. Also used by Test settings."""
        out = []
        typed = (settings.get("budget_url") or "").strip()
        if typed:
            try:
                used = data.service_url(typed)
                feed = data.fetch(used, date.today())  # just the balances
            except StepError as exc:
                out.append(Problem(str(exc), fix="recheck"))
            else:
                if used != typed.rstrip("/"):
                    out.append(Problem(f"Budget service address updated to {used} (it was {typed}, which doesn't "
                                       f"answer from the phone). {data.why_address(typed, used)}", blocking=False,
                                       fix="recheck", settings={"budget_url": used}))
                if feed.through:
                    out.append(Problem.passed(f"Budget service at {used}: {len(feed.balances)} accounts, bank data "
                                              f"through {data.mdy(feed.through)}."))
                else:
                    out.append(Problem(f"The budget service at {used} answers but has no transactions yet. Upload a "
                                       "bank export first.", fix="recheck"))
        try:
            items = sheets.read_items(settings)
        except StepError as exc:
            out.append(Problem(f"Budget sheet: {exc}", fix="settings"))
            return out
        tab = (settings.get("snapshot_tab") or "SnapShot").strip()
        incomes = sum(1 for i in items if i.section == "income")
        expenses = [i for i in items if i.section == "expense"]
        cancelled = sum(1 for i in expenses if i.cancelled)
        out.append(Problem.passed(f"Budget sheet: the {tab} tab lists {incomes} income and {len(expenses)} expense "
                                  f"lines" + (f" ({cancelled} cancelled)" if cancelled else "") + "."))
        try:
            rows = sheets.read_exceptions(settings)
        except StepError as exc:
            out.append(Problem(f"Exceptions tab: {exc}", blocking=False, fix="recheck"))
        else:
            out.append(Problem.passed(f"Exceptions tab: {len(rows)} charges set aside or disputed."))
        try:
            cash = sheets.read_cash(settings)
        except StepError as exc:
            out.append(Problem(f"Cash tab: {exc}", blocking=False, fix="recheck"))
        else:
            out.append(Problem.passed(f"Cash tab: {len(cash)} entries."))
        return out

    def commit(self, payload, settings):
        """Write every tab. TimeLine and Projected get no note line: their header stays in row 1 (you add rows to
        TimeLine); the tabs the code owns alone get one."""
        if not isinstance(payload, dict) or "tabs" not in payload:
            raise StepError("Nothing to write. Run the job first.")
        if "timeline_read" in payload:  # TimeLine as it was when this preview was made
            now = ledger.keys(sheets.read_timeline(settings, set()))
            if Counter(now) != Counter(payload["timeline_read"]):
                raise StepError("TimeLine has changed since this preview was made, so writing it now could lose "
                                "rows. Nothing was written: run Update budget again, then Write to sheet.")
        note = sheets.note(date.fromisoformat(payload["through"]))
        done = []
        if "cash" in payload:  # first: the tabs below already count these receipts
            done.append(sheets.write_cash(settings, payload["cash"]["read"], payload["cash"]))
        for key, rows in payload["tabs"].items():
            tab = (settings.get(key) or TABS[key]).strip()
            if key == "savings_tab":  # columns A-J only: the rest of the tab is typed by you
                done.append(sheets.write_columns(settings, tab, savings.OWN_COLUMNS, sheets.savings_note(
                    date.fromisoformat(payload["through"])), rows))
                continue
            done.append(sheets.write_tab(settings, tab, note if key in OWN_TABS else None, rows))
        return "; ".join(done)


PLUGIN = UpdateBudget()
PLUGINS = (PLUGIN, *upload.PLUGINS)

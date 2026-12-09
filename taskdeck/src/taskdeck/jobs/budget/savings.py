"""The Savings tab: what has been saved toward the weekly goal (SnapShot's transfer line into Save), week by week
(pure: no network, no Google).

The tab has two parts. Columns A to J are written by the job on every run. Columns L to O are typed by James:

    Stretch goal | $200.00              the weekly amount he'd like to save (optional)
    Started      | 12/9/2026            the first week counted (optional: else the earliest week with data)
    Date | Amount | Used for | Note     then the qualified uses of the savings, one per row

Money into Save counts as saved. Money out of Save counts against it (borrowed: owed back) unless it's listed as a
qualified use; a listed use is matched to a withdrawal from Save of the same amount within a week of its date.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from .data import Feed, Txn, md, mdy, money, sheet_date, week_start
from .snapshot import Item, cents

SAVE = "savings"
HAND_COLUMNS = "L:O"   # typed by James
OWN_COLUMNS = "A:J"    # written by the job
MATCH_DAYS = 7


@dataclass(frozen=True)
class Use:
    date: date
    amount: int        # cents, positive
    used_for: str
    note: str = ""


@dataclass
class Plan:
    stretch: int | None = None    # cents a week
    started: date | None = None
    uses: list[Use] = field(default_factory=list)


@dataclass
class Week:
    start: date
    deposited: int = 0
    qualified: int = 0
    borrowed: int = 0             # out of Save and not a qualified use
    total: int = 0                # saved since Started, at the end of the week
    goal: int = 0
    stretch_goal: int | None = None

    @property
    def saved(self) -> int:
        return self.deposited - self.borrowed


@dataclass
class Savings:
    weekly: int                   # the goal, cents a week (SnapShot's transfer lines into Save)
    stretch: int | None
    weeks: list[Week]             # oldest first
    used: list[tuple[Use, Txn]]   # qualified uses and the withdrawals they matched
    unmatched: list[Use]          # listed, but no withdrawal from Save fits yet


def parse(values: list[list[Any]]) -> Plan:
    """Columns L to O of the tab (row 1 first): the Stretch goal and Started rows, then the qualified uses under
    their header row (Date, Amount, Used for, Note)."""
    plan, header = Plan(), None
    for row in values:
        cells = [str(c).strip() for c in row] + ["", "", "", ""]
        first = cells[0].lower()
        if header is None:
            if first == "stretch goal":
                plan.stretch = cents(cells[1]) or None
            elif first == "started":
                plan.started = sheet_date(cells[1])
            elif first == "date":
                header = [c.lower() for c in cells]
            continue

        def col(name: str) -> str:
            i = header.index(name) if name in header else -1
            return cells[i] if i >= 0 else ""

        day, amount = sheet_date(col("date")), cents(col("amount"))
        if day and amount:
            plan.uses.append(Use(day, abs(amount), col("used for"), col("note")))
    return plan


def weekly_goal(items: list[Item]) -> int:
    return sum(i.amount or 0 for i in items if i.section == "transfer" and i.account == SAVE and not i.cancelled)


def _match(uses: list[Use], outs: list[Txn]) -> tuple[list[tuple[Use, Txn]], list[Use]]:
    """Each listed use to the closest unmatched withdrawal from Save of the same amount within a week."""
    free, used, unmatched = list(outs), [], []
    for use in sorted(uses, key=lambda u: u.date):
        fits = [t for t in free if -t.amount == use.amount and abs((t.date - use.date).days) <= MATCH_DAYS]
        if fits:
            t = min(fits, key=lambda t: abs((t.date - use.date).days))
            free.remove(t)
            used.append((use, t))
        else:
            unmatched.append(use)
    return used, unmatched


def build(items: list[Item], feed: Feed, plan: Plan, today: date) -> Savings:
    weekly = weekly_goal(items)
    txns = [t for t in feed.txns if t.account == SAVE]
    first = week_start(plan.started) if plan.started else week_start(min((t.date for t in txns), default=today))
    txns = [t for t in txns if t.date >= first]
    used, unmatched = _match(plan.uses, [t for t in txns if t.amount < 0])
    qualified = {id(t) for _, t in used}
    weeks, total, n, start = [], 0, 0, first
    while start <= week_start(today):
        n += 1
        w = Week(start, goal=weekly * n, stretch_goal=plan.stretch * n if plan.stretch else None)
        for t in txns:
            if start <= t.date < start + timedelta(days=7):
                if t.amount > 0:
                    w.deposited += t.amount
                elif id(t) in qualified:
                    w.qualified -= t.amount
                else:
                    w.borrowed -= t.amount
        total += w.saved
        w.total = total
        weeks.append(w)
        start += timedelta(days=7)
    return Savings(weekly, plan.stretch, weeks, used, unmatched)


def _ahead(saved: int, goal: int) -> str:
    return f"{money(saved - goal)} ahead" if saved >= goal else f"{money(goal - saved)} behind"


def summary(s: Savings) -> str:
    if not s.weeks:
        return "Savings: nothing to count yet."
    last = s.weeks[-1]
    text = f"Saved {money(last.total)} since {md(s.weeks[0].start)}."
    if s.weekly:
        text += f" Goal {money(s.weekly)} a week: {_ahead(last.total, last.goal)}."
    if last.stretch_goal:
        text += f" Stretch {money(s.stretch)} a week: {_ahead(last.total, last.stretch_goal)}."
    return text


def as_text(s: Savings) -> str:
    out = [summary(s)]
    if not s.weekly:
        out.append("No transfer line into Save on SnapShot (e.g. Savings, Daily → Save, Weekly, Wed), so there's no "
                   "goal to count against.")
    for w in s.weeks[-4:]:
        out.append(f"• Week of {md(w.start)}: in {money(w.deposited)}, borrowed {money(w.borrowed)}"
                   + (f", qualified {money(w.qualified)}" if w.qualified else "") + f"; saved {money(w.total)}")
    for u in s.unmatched:
        out.append(f"• {md(u.date)} {u.used_for or 'qualified use'} {money(u.amount)}: no withdrawal from Save "
                   "of that amount within a week of it yet.")
    return "\n".join(out)


def as_rows(s: Savings) -> list[list]:
    """Columns A to J: the summary, the weeks (newest first), then the qualified uses."""
    out = [[summary(s)], [],
           ["Week of", "Saved", "Goal", "Ahead / behind", "Deposited", "Borrowed", "Qualified uses",
            "Saved that week", "Stretch goal", "Stretch ahead / behind"]]
    for w in reversed(s.weeks):
        out.append([mdy(w.start), w.total / 100, w.goal / 100, (w.total - w.goal) / 100, w.deposited / 100,
                    w.borrowed / 100, w.qualified / 100, w.saved / 100,
                    "" if w.stretch_goal is None else w.stretch_goal / 100,
                    "" if w.stretch_goal is None else (w.total - w.stretch_goal) / 100])
    if s.used or s.unmatched:
        out += [[], ["Qualified uses", "Amount", "Used for", "Matched"]]
        for u, t in s.used:
            out.append([mdy(u.date), u.amount / 100, u.used_for, f"{t.description} ({mdy(t.date)})"])
        for u in s.unmatched:
            out.append([mdy(u.date), u.amount / 100, u.used_for, "not in Save yet"])
    return out

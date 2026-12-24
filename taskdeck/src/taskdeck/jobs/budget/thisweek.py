"""The ThisWeek tab: this budget week (Wednesday to Tuesday) item by item with every account's balance, then
the three weeks after, summed (pure: no network, no Google)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from . import exceptions, timeline
from .data import ACCOUNT_LABELS, ATM, CASH, TRANSFER, Feed, md, mdy, money, week_start
from .snapshot import Item

WEEKS_AFTER = 3
NOTICE = timedelta(weeks=8)  # how far ahead ThisWeek lists a yearly bill under Coming up


@dataclass
class Week:
    start: date                  # Wednesday
    income: int                  # cents in (not counting transfers between accounts)
    expenses: int                # cents out, as a positive number
    balances: dict[str, int]     # at the end of the Tuesday


@dataclass
class Upcoming:
    item: Item
    due: date
    account: str                 # the account it's paid from
    after: int | None            # that account's projected balance right after it (None: not in the projection)


@dataclass
class ThisWeek:
    start: date
    timeline: timeline.Timeline
    rows: list[timeline.Row]     # this week's
    weeks: list[Week]            # the ones after
    upcoming: list[Upcoming] = field(default_factory=list)  # yearly bills due within 8 weeks, soonest first
    today: date | None = None


def _moves(row: timeline.Row) -> bool:
    return row.category in (TRANSFER, ATM)


def build(items: list[Item], feed: Feed, today: date, rows: list[exceptions.Entry] = ()) -> ThisWeek:
    start = week_start(today)
    end = start + timedelta(days=7 * (1 + WEEKS_AFTER) - 1)
    # Projected far enough to see the yearly bills under Coming up; the tab itself shows only the 4 weeks.
    tl = timeline.build(items, feed, end=max(end, today + NOTICE), rows=rows,
                        start=min(start, feed.through.replace(day=1)))
    week_rows = [r for r in tl.rows if start <= r.date <= start + timedelta(days=6)]
    weeks = []
    balances = next((dict(r.balances) for r in reversed(tl.rows) if r.date < start + timedelta(days=7)),
                    dict(tl.rows[-1].balances) if tl.rows else {a: 0 for a in timeline.ACCOUNTS})
    for n in range(1, WEEKS_AFTER + 1):
        first, last = start + timedelta(days=7 * n), start + timedelta(days=7 * n + 6)
        these = [r for r in tl.rows if first <= r.date <= last and not _moves(r)]
        for r in tl.rows:
            if first <= r.date <= last:
                balances = dict(r.balances)
        weeks.append(Week(first, sum(r.amount for r in these if r.amount > 0),
                          -sum(r.amount for r in these if r.amount < 0), dict(balances)))
    return ThisWeek(start, tl, week_rows, weeks, _upcoming(items, tl, today), today)


def _upcoming(items: list[Item], tl: timeline.Timeline, today: date) -> list[Upcoming]:
    """Yearly bills due in the next 8 weeks and not paid yet: their projected rows, with the balance left after."""
    out = []
    for r in tl.rows:
        item = next((i for i in items if i.kind == "annual" and i.name == r.category and r.projected
                     and not i.cancelled and r.amount < 0), None)
        if item and today <= r.date <= today + NOTICE:
            out.append(Upcoming(item, r.date, r.account, r.balances[r.account]))
    return out


def upcoming_text(u: Upcoming, today: date) -> str:
    days = (u.due - today).days
    when = "today" if days == 0 else f"in {days} days" if days < 14 else f"in {days // 7} weeks"
    label = ACCOUNT_LABELS[u.account]
    left = (f"{label} will have it ({money(u.after)} left after)" if u.after >= 0
            else f"{label} will be {money(-u.after)} short: move it in before {md(u.due)}")
    return f"{u.item.name} {money(u.item.amount)}, due {md(u.due)} ({when}): {left}"


def title(tw: ThisWeek) -> str:
    return f"Week of Wednesday {md(tw.start)} to Tuesday {md(tw.start + timedelta(days=6))}"


def _balances(balances: dict[str, int]) -> str:
    return ", ".join(("cash on hand" if a == CASH else ACCOUNT_LABELS[a]) + f" {money(balances[a])}"
                     for a in timeline.ACCOUNTS)


def as_text(tw: ThisWeek) -> str:
    out = [title(tw) + f" (bank data through {md(tw.timeline.through)})"]
    for r in tw.rows:
        mark = "" if r.kind == timeline.ACTUAL else " (expected)"
        out.append(f"• {r.date:%a} {md(r.date)} {ACCOUNT_LABELS[r.account]}: {r.description} {money(r.amount)}{mark}")
    if tw.rows:
        end = tw.rows[-1].balances
        out.append("Balances: " + _balances(end))
    out += [f"• {n}" for n in tw.timeline.held]
    if tw.upcoming:
        out += ["", "COMING UP (yearly bills in the next 8 weeks)"]
        out += [f"• {upcoming_text(u, tw.today)}" for u in tw.upcoming]
    out.append("")
    out.append(f"NEXT {WEEKS_AFTER} WEEKS")
    for w in tw.weeks:
        out.append(f"• Week of {md(w.start)}: in {money(w.income)}, out {money(w.expenses)}; then "
                   + _balances(w.balances))
    return "\n".join(out)


def as_rows(tw: ThisWeek) -> list[list]:
    labels = ["Cash on hand" if a == CASH else ACCOUNT_LABELS[a] for a in timeline.ACCOUNTS]
    out = [[title(tw)]] + timeline.as_rows(tw.timeline, tw.rows) + [[n] for n in tw.timeline.held]
    if tw.upcoming:
        out += [[], ["Coming up: yearly bills in the next 8 weeks"]]
        out += [[upcoming_text(u, tw.today)] for u in tw.upcoming]
    out += [[], [f"Next {WEEKS_AFTER} weeks"], ["Week of", "Income", "Expenses", *labels, "Total"]]
    for w in tw.weeks:
        out.append([f"{mdy(w.start)}", w.income / 100, w.expenses / 100,
                    *[w.balances[a] / 100 for a in timeline.ACCOUNTS], sum(w.balances.values()) / 100])
    return out

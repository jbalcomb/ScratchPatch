"""Day-by-day balances: the bank's actual transactions this month, then what the budget list says is
coming, through the end of next month (pure: no network, no Google)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

from . import exceptions
from .data import (
    ACCOUNT_LABELS, ATM, BANK, CASH, CASH_FROM, CASH_KEPT_IN, PENDING, TIMELINE, TRANSFER, Feed, Txn, add_months,
    before_opening, cash_opening, cash_payments, cash_side, cash_withdrawal, due_date, is_atm, md, mdy, money, month_end, week_start,
)
from .reconcile import yearly_payment
from .snapshot import Item

ACCOUNTS = tuple(ACCOUNT_LABELS)  # column order: checking (Daily), bills, savings (Save), cash
BANK_ACCOUNTS = tuple(a for a in ACCOUNTS if a != CASH)
ACTUAL, PROJECTED = "actual", "projected"


@dataclass
class Row:
    date: date
    account: str
    description: str
    category: str
    amount: int                  # cents
    balances: dict[str, int]     # every account's balance after this row
    kind: str = PROJECTED        # ACTUAL (from the bank or the Cash tab) or PROJECTED
    bank_balance: int | None = None  # for an actual bank row: the bank's running balance after it
    pending: bool = False        # pending at the bank, or typed on TimeLine for a bank account: not in the bank's
                                 # running balance yet

    @property
    def projected(self) -> bool:
        return self.kind != ACTUAL


@dataclass
class Timeline:
    start: date
    through: date                 # last day of bank data
    end: date
    rows: list[Row] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    held: list[str] = field(default_factory=list)  # transfers left out by their condition (also in notes)

    def first_negative(self) -> dict[str, Row]:
        """Per account, the first projected row that leaves it below zero."""
        out: dict[str, Row] = {}
        for row in self.rows:
            if row.projected and row.balances[row.account] < 0:
                out.setdefault(row.account, row)
        return out

    def lowest(self) -> dict[str, tuple[int, date]]:
        """Per account, the lowest projected balance and the day it happens."""
        out: dict[str, tuple[int, date]] = {}
        for row in self.rows:
            if row.kind == PROJECTED:
                for a in ACCOUNTS:
                    if a not in out or row.balances[a] < out[a][0]:
                        out[a] = (row.balances[a], row.date)
        return out


def _account(item: Item, txns: list[Txn]) -> str:
    """SnapShot's Account column; when blank, the account that last paid in this category; else Daily."""
    if item.account:
        return item.account
    seen = [t.account for t in txns if t.category == item.name]
    return seen[-1] if seen else "checking"


def _months(start: date, end: date) -> list[date]:
    out, m = [], start.replace(day=1)
    while m <= end:
        out.append(m)
        m = add_months(m, 1)
    return out


def _paid_in(txns: list[Txn], item: Item, first: date, last: date) -> bool:
    if item.account == CASH and item.kind != "annual":  # Rent: the month a Cash tab payment pays, when it was made
        return first.replace(day=1) in cash_payments(txns, item.name)
    return any(t.category == item.name and first <= t.date <= last for t in txns)


def _income(items: list[Item], feed: Feed, name: str, week: date) -> tuple[int, bool]:
    """A week's income of one line (Instacart): what came in (the bank's, or typed on TimeLine while pending),
    else, while it hasn't, its SnapShot baseline. And whether that's what came in."""
    came = sum(t.amount for t in feed.txns
               if t.category == name and t.amount > 0 and week_start(t.date) == week)
    if came:
        return came, True
    baseline = next((i.amount or 0 for i in items if i.section == "income" and i.name == name and not i.cancelled), 0)
    return baseline, False


def _transfer(item: Item, feed: Feed, through: date, end: date, events: list[Row], tl: "Timeline" = None,
              items: list[Item] = ()) -> None:
    """A weekly transfer on SnapShot (Bills funding: Daily to Bills; a savings line: Daily to Save), on its weekday:
    a row out of one account and a row into the other. A week's is left out when a transfer between those two
    accounts is already in that week (from the bank, or typed on TimeLine while it's pending); this week's, when
    it isn't, is expected the day after the bank data ends. A transfer with a condition (SnapShot "When Instacart
    ≥ $700") is made only in a week whose income reaches it: the deposit when it's in, else the baseline."""
    source, dest = item.source or "checking", item.account
    sent = {(t.date, -t.amount) for t in feed.txns
            if t.account == source and t.category == TRANSFER and t.amount < 0}
    done = {week_start(t.date) for t in feed.txns
            if t.account == dest and t.category == TRANSFER and t.amount > 0 and (t.date, t.amount) in sent}
    week = week_start(through)
    day, days = week + timedelta(days=(item.day - week.weekday()) % 7), []  # this week's
    if day <= through:  # its day is in the bank data already: expected the day after, unless it's done
        if week not in done and through + timedelta(days=1) < week + timedelta(days=7):
            days.append(through + timedelta(days=1))
        day += timedelta(days=7)
    while day <= end:
        if week_start(day) not in done:
            days.append(day)
        day += timedelta(days=7)
    held = []
    for day in days:
        if day <= end and item.when:
            name, least = item.when
            income, came = _income(items, feed, name, week_start(day))
            if income < least:
                held.append((day, income, came))
                continue
        if day <= end:
            events.append(Row(day, source, f"{item.name} (to {ACCOUNT_LABELS[dest]})", TRANSFER, -item.amount, {}))
            events.append(Row(day, dest, f"{item.name} (from {ACCOUNT_LABELS[source]})", TRANSFER, item.amount, {}))
    if held and tl is not None:
        name, least = item.when
        for day, income in [(d, i) for d, i, came in held if came]:
            tl.held.append(f"{item.name}: {name} {money(income)} the week of {md(week_start(day))}, under "
                           f"{money(least)}, so no transfer that week.")
        later = [(d, i) for d, i, came in held if not came]
        if later:
            tl.held.append(f"{item.name}: not projected from the week of {md(week_start(later[0][0]))} on: it's "
                           f"made only in a week with {name} of {money(least)} or more, and the baseline is "
                           f"{money(later[0][1])}.")


def _money_in_first(events: list[Row]) -> None:
    """Within a day, the actual rows that follow no bank balance (Cash, and pending rows typed on TimeLine) in
    their own places, money in first: cash withdrawn, or a deposit still pending, is there before it's spent."""
    slots: dict[date, list[int]] = {}
    for i, r in enumerate(events):
        if r.kind == ACTUAL and (r.account == CASH or r.pending):
            slots.setdefault(r.date, []).append(i)
    for places in slots.values():
        for i, r in zip(places, sorted((events[i] for i in places), key=lambda r: -r.amount)):
            events[i] = r


def build(items: list[Item], feed: Feed, end: date | None = None, rows: list[exceptions.Entry] = (),
          start: date | None = None) -> Timeline:
    through = feed.through
    if through is None:
        raise ValueError("no bank data")
    start = start or through.replace(day=1)
    end = end or month_end(add_months(through, 1))
    tl = Timeline(start, through, end)
    applied = exceptions.apply(list(rows), feed.txns)

    # Balances at the start: before each bank account's first transaction from then on. Cash is what the Cash
    # tab and the ATM say: its entries, plus ATM withdrawals (minus deposits) from its first entry on (the first
    # entry is the cash on hand then). With no Cash tab entries, Cash starts at $0 here.
    opening = cash_opening(feed.txns)
    early = [t for t in feed.txns if before_opening(t, opening)]
    cash = [t for t in feed.txns if t.account == CASH and not before_opening(t, opening)]
    origin = opening.date if opening else start
    if early:
        tl.notes.append(f"Cash on hand starts from the Cash tab's first row ({money(opening.amount)} on "
                        f"{md(opening.date)}), so these earlier Cash tab rows count as spending but not in it: "
                        + ", ".join(f"{md(t.date)} {t.description} {money(t.amount)}" for t in early) + ".")
    # The cash side of each ATM withdrawal or deposit, dated the day it was made (its bank side keeps the
    # posting date, to stay in step with the bank's running balance).
    side_of = {id(t): cash_side(t) for t in feed.txns if is_atm(t)}
    sides = [s for s in side_of.values() if s.date >= origin]
    balances = {a: feed.balances.get(a, (0, through))[0] for a in BANK_ACCOUNTS} | {CASH: (
        sum(t.amount for t in cash if t.date < start) + sum(s.amount for s in sides if s.date < start))}
    actual = [t for t in feed.txns if start <= t.date and (t.date <= through or t.source != BANK)
              and not before_opening(t, opening)]
    for a in BANK_ACCOUNTS:
        first = next((t for t in actual if t.account == a), None)
        if first and first.balance is not None:
            balances[a] = first.balance - first.amount

    events: list[Row] = []
    for t in actual:
        status = applied.status_of(t)
        events.append(Row(t.date, t.account, t.description + (f" ({status})" if status else ""), t.category or "",
                          t.amount, {}, ACTUAL, t.balance,
                          t.source in (TIMELINE, PENDING) and t.account in BANK_ACCOUNTS))
        side = side_of.get(id(t))
        if side is not None and side.date >= max(origin, start):  # a withdrawal moves money into Cash
            events.append(Row(side.date, CASH, side.description, ATM, side.amount, {}, ACTUAL))

    def add(day: date, item: Item, amount: int, description: str = ""):
        events.append(Row(day, _account(item, feed.txns), description or item.name, item.name, amount, {}))

    for item in items:
        if item.section == "transfer" and not item.cancelled:
            _transfer(item, feed, through, end, events, tl, items)
            continue
        if item.cancelled or not item.amount:
            if not item.cancelled and item.section == "expense" and item.kind == "spending":
                tl.notes.append(f"{item.name}: no amount set on SnapShot, so nothing is projected for it.")
            continue
        sign = 1 if item.section == "income" else -1
        if item.weekly and item.day is not None:  # weekly on a weekday (Instacart: Wednesday)
            # Not in a budget week that already has it (a deposit typed on TimeLine while it's pending).
            had = {week_start(t.date) for t in feed.txns if t.category == item.name and t.date > through}
            day = through + timedelta(days=(item.day - through.weekday()) % 7 or 7)
            while day <= end:
                if week_start(day) not in had:
                    add(day, item, sign * item.amount, f"{item.name} (baseline)" if sign > 0 else "")
                day += timedelta(days=7)
        elif item.kind == "spending" and item.section == "income":
            tl.notes.append(f"{item.name}: income with no Day of Period, so nothing is projected for it.")
        elif item.kind == "spending":
            # Each budget week's target on its Wednesday; this week only what's left of it.
            # Spending already in a week (the bank's, and rows typed on TimeLine while pending) comes off it.
            weekly = item.amount if item.weekly else item.amount // 4
            week = week_start(through)

            def spent(first: date) -> int:
                return -sum(t.amount for t in feed.by_line  # a charge split by its receipt counts by line
                            if t.category == item.name and first <= t.date <= first + timedelta(days=6))

            left = weekly - spent(week)
            if left > 0 and through + timedelta(days=1) <= week + timedelta(days=6):
                add(through + timedelta(days=1), item, -left, f"{item.name} (rest of this week)")
            day = week + timedelta(days=7)
            while day <= end:
                left = weekly - spent(day)
                if left > 0:
                    add(day, item, -left, f"{item.name} (week)" if left == weekly else f"{item.name} (rest of week)")
                day += timedelta(days=7)
        elif item.kind == "annual":
            if item.day:
                for year in range(start.year, end.year + 1):
                    due = due_date(year, *item.day)
                    if through < due <= end and not yearly_payment(item, feed.txns, due):
                        add(due, item, sign * item.amount)
        else:  # monthly, on its day
            for m in _months(start, end):
                due = due_date(m.year, m.month, item.day)
                if not start <= due <= end:
                    continue
                if _paid_in(feed.txns, item, m, month_end(m)):
                    continue  # paid (or disputed) this month already
                if due > through:  # one already due and not paid isn't projected: it's a debt now (Debts tab)
                    if _account(item, feed.txns) == CASH and not cash_withdrawal(feed.txns, due, item.amount):
                        # Its money is kept in Bills: moved to Daily, withdrawn at the ATM, then paid in cash.
                        events.append(Row(due, CASH_KEPT_IN, f"{item.name} money to Daily", TRANSFER, -item.amount, {}))
                        events.append(Row(due, CASH_FROM, f"{item.name} money from Bills", TRANSFER, item.amount, {}))
                        events.append(Row(due, CASH_FROM, f"ATM withdrawal for {item.name}", ATM, -item.amount, {}))
                        events.append(Row(due, CASH, f"ATM withdrawal for {item.name}", ATM, item.amount, {}))
                    add(due, item, sign * item.amount)

    # Same day: actual before projected, money in before money out (the bank's own order kept for actual rows).
    events.sort(key=lambda r: (r.date, r.kind != ACTUAL, 0 if r.kind == ACTUAL else -r.amount))
    _money_in_first(events)
    # A pending row (typed on TimeLine) isn't in the bank's running balance yet: carry it on top of it, so the
    # balances match the bank's screen.
    pending = dict.fromkeys(BANK_ACCOUNTS, 0)
    for row in events:
        if row.pending:
            pending[row.account] += row.amount
        balances[row.account] = (row.bank_balance + pending[row.account] if row.bank_balance is not None
                                 else balances[row.account] + row.amount)
        row.balances = dict(balances)
        tl.rows.append(row)
    return tl


def as_text(tl: Timeline) -> str:
    out = [f"Bank data through {md(tl.through)}; projected to {md(tl.end)}."]
    negative = tl.first_negative()
    for a, (low, day) in tl.lowest().items():
        line = f"• {ACCOUNT_LABELS[a]}: lowest {money(low)} on {md(day)}"
        if a in negative:
            row = negative[a]
            how = (f"take out at least {money(-low)} in cash" if a == CASH
                   else f"move at least {money(-low)} into {ACCOUNT_LABELS[a]}")
            line += (f". Goes negative on {md(row.date)} ({row.description} {money(row.amount)}): {how} "
                     f"before then to stay above zero to {md(tl.end)}")
        out.append(line)
    out += [f"• {n}" for n in tl.notes + tl.held]
    return "\n".join(out)


def _col(n: int) -> str:
    """Column letter for a 0-based column index (A..Z is plenty here)."""
    return chr(ord("A") + n)


def as_rows(tl: Timeline, rows: list[Row] | None = None, kind: bool = True, newest_first: bool = False,
            header_row: int | None = None) -> list[list]:
    """The rows for a tab: Date, Account, Description, Category, Amount, a balance per account, Total, and with
    ``kind`` an Actual / Expected column (Pending: typed on TimeLine, not posted by the bank yet). With ``header_row`` (the sheet row the header lands on), Total is a
    formula summing the balances, so a row copied by hand carries it along."""
    labels = [ACCOUNT_LABELS[a] for a in ACCOUNTS]
    out = [["Date", "Account", "Description", "Category", "Amount", *labels, "Total"] + (["Actual / Expected"] * kind)]
    first, last = _col(5), _col(4 + len(ACCOUNTS))  # the balance columns: F to I
    chosen = tl.rows if rows is None else rows
    for n, r in enumerate(reversed(chosen) if newest_first else chosen, start=1):
        total = (f"=SUM({first}{header_row + n}:{last}{header_row + n})" if header_row is not None
                 else sum(r.balances.values()) / 100)
        out.append([f"{mdy(r.date)}", ACCOUNT_LABELS[r.account], r.description, r.category, r.amount / 100,
                    *[r.balances[a] / 100 for a in ACCOUNTS], total]
                   + (["Expected" if r.kind != ACTUAL else "Pending" if r.pending else "Actual"] * kind))
    return out


def timeline_rows(tl: Timeline) -> list[list]:
    """The TimeLine tab: what has happened (the bank, the Cash tab, rows typed there), newest first."""
    return as_rows(tl, [r for r in tl.rows if r.kind == ACTUAL], kind=False, newest_first=True, header_row=1)


def projected_rows(tl: Timeline) -> list[list]:
    """The Projected tab: the same history, then what's expected, newest first."""
    return as_rows(tl, newest_first=True, header_row=1)

"""The TimeLine tab: every real transaction, from the bank exports, the bank's pending rows, the Cash tab and rows
typed on TimeLine itself (pending at the bank, or not entered anywhere else). See the design doc.

The same transaction can come from more than one place. The more official one replaces the other: bank export
(with the cash side of each ATM withdrawal, dated the day it was made), then the bank's pending rows (read off its
activity page), then the Cash tab, then a TimeLine row. Pending rows written on TimeLine (their description ends
"(pending)") are replaced whole by each new capture of their account, so one the bank no longer lists goes too.
They match when they're in
the same account for the same amount, and the replacing one is dated the same day or later (a purchase posts a
day or two after it's made).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from taskdeck.core import StepError

from .data import CASH, NICKNAMES, PENDING_MARK, TIMELINE, Txn, add_months, cash_side, is_atm, sheet_date
from .snapshot import cents

WINDOW_MONTHS = 3  # TimeLine starts on the 1st of the month three months back
COLUMNS = ["Date", "Account", "Description", "Category", "Amount"]  # TimeLine's first columns


def window_start(today: date) -> date:
    return add_months(today, -WINDOW_MONTHS)


def parse(values: list[list[Any]], line_names: set[str] = frozenset()) -> list[Txn]:
    """TimeLine's rows (under the header row whose first cell is "Date"): Date, Account, Description, Category,
    Amount. Without a Category, a Description that is a SnapShot line's name counts as that line.

    Refuses (StepError) when the tab has rows but no header row with those columns: writing the tab would then
    drop the rows typed there. An empty tab is fine (the first run)."""
    if not any(any(str(c).strip() for c in row) for row in values):
        return []
    h = next((i for i, row in enumerate(values) if row and str(row[0]).strip().lower() == "date"), None)
    header = [str(c).strip().lower() for c in values[h]] if h is not None else []
    missing = [c for c in COLUMNS if c.lower() not in header]
    if missing:
        raise StepError(f"TimeLine's header row is {'missing' if h is None else 'changed'}: it needs the columns "
                        f"{', '.join(COLUMNS)} (missing: {', '.join(missing)}). Fix the header in row 1, then run "
                        "the job again. Nothing was written.")
    names = {n.lower(): n for n in line_names}

    def col(row, name):
        i = header.index(name) if name in header else -1
        return str(row[i]).strip() if 0 <= i < len(row) else ""

    out = []
    for row in values[h + 1:]:
        day, amount, account = sheet_date(col(row, "date")), cents(col(row, "amount")), NICKNAMES.get(
            col(row, "account").lower())
        if day is None or not amount or account is None:
            continue
        description = col(row, "description")
        category = col(row, "category") or names.get(description.lower())
        out.append(Txn(account, day, description, amount, None, category or None, TIMELINE))
    return out


def atm_cash_sides(bank: list[Txn]) -> list[Txn]:
    """The cash side of each ATM withdrawal (cash in) and deposit (cash out)."""
    return [cash_side(t) for t in bank if is_atm(t)]


def _unmatched(entries: list[Txn], official: list[Txn]) -> list[Txn]:
    """The entries no official transaction covers; each official one covers at most one entry, the earliest
    dated one it can (same account and amount, dated the same day or later)."""
    used: set[int] = set()
    out = []
    for e in sorted(entries, key=lambda t: t.date):
        match = min((o for o in official if id(o) not in used and o.account == e.account and o.amount == e.amount
                     and o.date >= e.date), key=lambda o: o.date, default=None)
        if match is None:
            out.append(e)
        else:
            used.add(id(match))
    return out


def _restated(typed: list[Txn], cash_tab: list[Txn]) -> tuple[list[Txn], list[Txn]]:
    """TimeLine's Cash rows that are a Cash tab entry written there before, whose amount has since been changed on
    the Cash tab (same date and description): left out, so the old amount doesn't stay on as a row of its own.
    Returns the TimeLine rows left, and the Cash tab entries not used for that."""
    def key(t: Txn):
        return t.date, t.description.strip().lower()

    # An entry still on TimeLine at its own amount too keeps covering that row.
    exact = {(key(t), t.amount) for t in typed if t.account == CASH}
    entered = {(key(c), c.amount) for c in cash_tab}
    free = list(cash_tab)
    left = []
    for t in typed:
        same = next((c for c in cash_tab if t.account == CASH and key(c) == key(t) and c.amount != t.amount
                     and (key(t), t.amount) not in entered), None)
        if same is None:
            left.append(t)
        elif (key(same), same.amount) not in exact and same in free:
            free.remove(same)
    return left, free


def merge(bank: list[Txn], cash_tab: list[Txn], typed: list[Txn], start: date, pending: list[Txn] = (),
          captured=()) -> list[Txn]:
    """What to add to the bank transactions: the bank's pending rows it hasn't posted yet, the Cash tab entries
    the bank doesn't cover, and the TimeLine rows (from ``start`` on; older ones have scrolled off) that none of
    those covers. TimeLine's pending rows of an account in ``captured`` are left out: its capture replaces them."""
    official = bank + atm_cash_sides(bank)
    held = _unmatched(list(pending), bank)
    cash = _unmatched(cash_tab, official)
    typed = [t for t in typed if not (t.account in captured and t.description.endswith(PENDING_MARK))]
    typed, free = _restated([t for t in typed if t.date >= start], cash_tab)
    return held + cash + _unmatched(typed, official + held + free)


def keys(txns: list[Txn]) -> list[str]:
    """Each transaction as "date|account|cents": what TimeLine's rows are checked by before a write."""
    return sorted(f"{t.date.isoformat()}|{t.account}|{t.amount}" for t in txns)


def row_keys(rows: list[list]) -> list[str]:
    """The same for rows laid out for the TimeLine tab (header first)."""
    out = []
    for r in rows[1:]:
        day, account = sheet_date(str(r[0])), NICKNAMES.get(str(r[1]).lower())
        if day and account:
            out.append(f"{day.isoformat()}|{account}|{round(float(r[4]) * 100)}")
    return sorted(out)

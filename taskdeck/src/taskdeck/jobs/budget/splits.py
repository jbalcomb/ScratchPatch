"""Charges split by line, from their receipts' items (pure, but for the fetch).

photo-ocr matches each receipt to its bank charge (or marks it Paid cash, which puts it on the Cash tab) and its
items to products, and each product has a SnapShot line. ``GET <photo-ocr>/api/reconcile/splits`` gives, for each
such receipt, its items' totals by line. A charge with a split counts toward each line's spending: one part per
line other than its own category, and what's left (tax, items with no line yet) stays in its own category.

Only the spending counts change (weekly targets, Reconcile). TimeLine keeps one row per charge, so the bank's
balances and the matching of typed rows are the same as without splits.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date

from taskdeck.shared.http import HttpError, get_json

from .cashreceipts import RECEIPT_NOTE
from .data import BANK, CASH, CASH_TAB, Txn, md, money, sheet_date


@dataclass(frozen=True)
class Split:
    receipt: int
    account: str | None        # the charge's account (budget's names); None for a receipt paid in cash
    date: date | None          # the charge's date as budget has it; None for one paid in cash
    description: str
    amount: int                # the charge, in cents (negative); 0 for one paid in cash
    lines: dict[str, int]      # line -> its items' total, in cents (positive)


def fetch(url: str, timeout: float = 20) -> tuple[list[Split], str | None]:
    """The splits, or a problem (the rest of the budget still updates without them)."""
    try:
        data = get_json(url.rstrip("/") + "/api/reconcile/splits", timeout=timeout)
    except HttpError as exc:
        if exc.status == 404:
            return [], "photo-ocr doesn't split receipts by line yet (it needs its splits update)."
        return [], f"Couldn't get the receipt splits from photo-ocr ({exc}), so charges count whole."
    out = []
    for r in (data.get("receipts") or []) if isinstance(data, dict) else []:
        lines = {str(k).strip(): v for k, v in (r.get("lines") or {}).items()
                 if str(k).strip() and isinstance(v, int) and v > 0}
        if not isinstance(r.get("receipt_id"), int) or not lines:
            continue
        bank = r.get("bank") or {}
        if r.get("paid_cash"):
            out.append(Split(r["receipt_id"], None, None, "", 0, lines))
        elif isinstance(bank.get("amount"), int) and sheet_date(str(bank.get("date") or "")):
            out.append(Split(r["receipt_id"], bank.get("account"), sheet_date(str(bank["date"])),
                             str(bank.get("description") or ""), bank["amount"], lines))
    return out, None


def _charge(t: Txn, s: Split) -> bool:
    if s.account is None:
        m = RECEIPT_NOTE.search(t.note or "")
        return t.source == CASH_TAB and t.account == CASH and bool(m) and int(m.group(1)) == s.receipt
    return (t.source == BANK and t.account == s.account and t.date == s.date and t.amount == s.amount
            and t.description == s.description)


def apply(txns: list[Txn], splits: list[Split]) -> tuple[list[Txn], list[str]]:
    """The transactions with each split charge in parts (in its place), and a line on each charge that was
    split or couldn't be."""
    left = list(splits)
    out, lines = [], []
    for t in txns:
        s = next((s for s in left if _charge(t, s)), None)
        if s is None or t.amount >= 0:
            out.append(t)
            continue
        left.remove(s)
        moved = {line: c for line, c in s.lines.items() if line != t.category}
        if not moved:  # every item is in the charge's own category
            out.append(t)
            continue
        rest = t.amount + sum(moved.values())
        what = f"{md(t.date)} {t.shop} {money(-t.amount)}"
        if rest > 0:
            out.append(t)
            lines.append(f"{what}: receipt #{s.receipt}'s lines come to more than the charge, so it counts whole "
                         f"as {t.category or 'no Line'}.")
            continue
        parts = [replace(t, amount=-c, category=line, balance=None, description=f"{t.description} ({line} part)")
                 for line, c in sorted(moved.items())]
        out += parts + ([replace(t, amount=rest)] if rest else [])
        lines.append(f"{what}: " + ", ".join(f"{line} {money(c)}" for line, c in sorted(moved.items()))
                     + (f", the rest {money(-rest)} {t.category or 'no Line'}" if rest else "")
                     + f" (receipt #{s.receipt}).")
    return out, lines

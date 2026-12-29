"""Cash receipts onto the Cash tab (pure, but for the two fetches).

A receipt photo-ocr has marked Paid cash has no bank charge: it becomes a Cash tab entry (date, store, the total
as money out, a Line from rules.txt, "receipt #id" in the Note so it's added once).

The Cash tab's **Cash reconciliation** rows are the adjustments that make cash on hand match what was there when
it was counted. A receipt dated on or before one arrives after it was worked out: the money it spent is already
inside that adjustment. So the receipt is added and the first reconciliation on or after its date grows by the
same amount (its Note says so), and cash on hand on that date stays what was counted.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from taskdeck.shared.http import HttpError, get_json

from .data import md, mdy, money, sheet_date
from .snapshot import cents

RECONCILIATION = "Cash reconciliation"
RECEIPT_NOTE = re.compile(r"receipt #(\d+)", re.I)
HEADER = ["Date", "Description", "Amount", "Line", "Note"]


@dataclass(frozen=True)
class Receipt:
    id: int
    date: date
    store: str
    total: int  # cents, positive


@dataclass
class Fix:
    row: int        # the Cash tab's row number (1 = the header)
    amount: int     # cents: the reconciliation's new amount
    note: str


@dataclass
class Plan:
    add: list[list[Any]] = field(default_factory=list)   # new Cash tab rows, in the tab's column order
    fixes: list[Fix] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)       # what it does, for the preview
    problem: str | None = None                           # why no receipts were checked, when that's the case

    @property
    def changes(self) -> bool:
        return bool(self.add or self.fixes)


def fetch(url: str, timeout: float = 20) -> tuple[list[Receipt], str | None]:
    """photo-ocr's receipts marked Paid cash: GET <url>/api/reconcile/cash. A problem instead of an error, so
    the rest of the budget still updates."""
    try:
        data = get_json(url.rstrip("/") + "/api/reconcile/cash", timeout=timeout)
    except HttpError as exc:
        if exc.status == 404:
            return [], "photo-ocr doesn't list cash receipts yet (it needs its Paid cash update)."
        return [], f"Couldn't get the cash receipts from photo-ocr ({exc}), so none were added."
    out = []
    for r in (data.get("receipts") or []) if isinstance(data, dict) else []:
        day = sheet_date(str(r.get("purchase_date") or ""))
        if isinstance(r.get("id"), int) and day and isinstance(r.get("total"), int) and r["total"] > 0:
            out.append(Receipt(r["id"], day, str(r.get("merchant") or "Cash purchase").strip(), r["total"]))
    return out, None


def categories(budget_url: str, stores: list[str], timeout: float = 20) -> tuple[list[str | None], list[str | None]]:
    """rules.txt's category and stores.tsv's store name for each receipt's store, from the budget service; none
    (blank Lines, the store as read) when it can't say."""
    blank = [None] * len(stores)
    if not stores:
        return [], []
    query = urllib.parse.urlencode([("d", s) for s in stores] + [("account", "cash")])
    try:
        got = get_json(f"{budget_url.rstrip('/')}/api/categorize?{query}", timeout=timeout)
    except HttpError:
        return blank, blank
    if not isinstance(got, dict):
        return blank, blank

    def each(key):
        v = got.get(key)
        return v if isinstance(v, list) and len(v) == len(stores) else blank

    return each("categories"), each("stores")


def known_ids(values: list[list[Any]]) -> set[int]:
    """Receipt ids already on the Cash tab (in any cell, the Note normally)."""
    return {int(m) for row in values[1:] for c in row for m in RECEIPT_NOTE.findall(str(c))}


def _columns(values: list[list[Any]]) -> list[str]:
    return [str(c).strip().lower() for c in values[0]] if values else [h.lower() for h in HEADER]


def plan(values: list[list[Any]], receipts: list[Receipt], lines: dict[int, str | None],
         names: dict[int, str | None] | None = None) -> Plan:
    """The Cash tab rows to add for receipts not on it yet, and the reconciliation rows they change. ``lines``
    and ``names`` are each receipt's Line and store name (budget's rules.txt and stores.tsv)."""
    names = names or {}
    out = Plan()
    header = _columns(values)
    if not values or "amount" not in header or "date" not in header:
        if receipts:
            out.problem = "The Cash tab needs a header row with Date and Amount, so no cash receipts were added."
        return out
    col = {name: header.index(name) for name in ("date", "description", "amount", "line", "note") if name in header}

    def cell(row, name):
        i = col.get(name)
        return str(row[i]).strip() if i is not None and i < len(row) else ""

    recon = []  # [row number, date, amount, note, additions], oldest first
    for n, row in enumerate(values[1:], start=2):
        day, amount = sheet_date(cell(row, "date")), cents(cell(row, "amount"))
        if day and amount is not None and cell(row, "description").lower() == RECONCILIATION.lower():
            recon.append([n, day, amount, cell(row, "note"), []])
    recon.sort(key=lambda r: r[1])
    # The first row is the cash on hand the tab starts from: a receipt from before it was spent before then.
    opening = next((sheet_date(cell(row, "date")) for row in values[1:]
                    if sheet_date(cell(row, "date")) and cents(cell(row, "amount")) is not None), None)
    seen = known_ids(values)
    for r in sorted((r for r in receipts if r.id not in seen), key=lambda r: (r.date, r.id)):
        row = [""] * len(header)
        row[col["date"]] = mdy(r.date)
        row[col["amount"]] = -r.total / 100
        if "description" in col:
            row[col["description"]] = names.get(r.id) or r.store
        if "line" in col:
            row[col["line"]] = lines.get(r.id) or ""
        if "note" in col:
            row[col["note"]] = f"receipt #{r.id} (photo-ocr)"
        out.add.append(row)
        store = names.get(r.id) or r.store
        text = f"{md(r.date)} {store} {money(-r.total)} (receipt #{r.id})"
        target = next((x for x in recon if x[1] >= r.date), None)
        if opening and r.date < opening:
            text += f": before the Cash tab's start ({md(opening)}), so it counts as spending, not in cash on hand"
        elif target:
            target[4].append((r, target[2]))
            target[2] += r.total
            text += f": the {md(target[1])} cash reconciliation becomes {money(target[2], sign=True)}"
        out.lines.append(text)
    for n, day, amount, note, adds in recon:
        if not adds:
            continue
        parts = [note] if note else []
        if not re.search(r"\bwas [+-]?\$", note):
            parts.append(f"was {money(adds[0][1], sign=True)}")
        parts += [f"{money(r.total, sign=True)} for receipt #{r.id} {names.get(r.id) or r.store} {md(r.date)}"
                  for r, _ in adds]
        out.fixes.append(Fix(n, amount, "; ".join(parts)))
    return out


def apply(values: list[list[Any]], p: Plan) -> list[list[Any]]:
    """The Cash tab as it will be once written: the fixes made and the rows added."""
    if not p.changes:
        return values
    header = _columns(values)
    rows = [list(r) for r in values]
    for f in p.fixes:
        row = rows[f.row - 1]
        row += [""] * (len(header) - len(row))
        row[header.index("amount")] = f.amount / 100
        if "note" in header:
            row[header.index("note")] = f.note
    return rows + [list(r) for r in p.add]


def column(values: list[list[Any]], name: str) -> str:
    """The tab's column letter for a header name (A-Z)."""
    return chr(ord("A") + _columns(values).index(name))

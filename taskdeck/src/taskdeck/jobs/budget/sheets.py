"""The budget sheet: read the SnapShot and Exceptions tabs; each job writes only its own tab, which it creates."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from taskdeck.core import StepError
from taskdeck.shared.google import (
    GoogleError, ServiceAccountCredentials, ServiceAccountKey, SheetsClient, a1_range, key_problems,
)

from . import cashbook, cashreceipts, exceptions, ledger, savings, snapshot
from .data import mdy


def client(settings: dict[str, Any], timeout: float = 30) -> SheetsClient:
    key_text = (settings.get("service_account_json") or "").strip()
    if not key_text:
        raise StepError("Add the Google service account key in this job's settings (the tune icon at the top).")
    try:
        key = ServiceAccountKey.from_json(key_text)
        key.check()
    except GoogleError as exc:
        raise StepError(str(exc)) from None
    return SheetsClient(ServiceAccountCredentials(key), (settings.get("sheet_id") or "").strip(), timeout=timeout)


setup_problems = key_problems


def read_items(settings: dict[str, Any]) -> list[snapshot.Item]:
    """The SnapShot lines; a line whose name is struck through counts as cancelled."""
    tab = (settings.get("snapshot_tab") or "SnapShot").strip()
    try:
        grid = client(settings).get_grid(a1_range(tab))
    except GoogleError as exc:
        raise StepError(str(exc)) from None
    values = [[text for text, _ in row] for row in grid]
    struck = {r for r, row in enumerate(grid) if row and row[0][1]}
    return snapshot.parse(values, tab, struck)


def _optional_tab(settings: dict[str, Any], tab: str) -> list[list[Any]]:
    """A tab's values; none when the sheet has no such tab."""
    try:
        c = client(settings)
        if not any(t.get("title") == tab for t in c.tabs()):
            return []
        return c.get_values(a1_range(tab))
    except GoogleError as exc:
        raise StepError(str(exc)) from None


def read_exceptions(settings: dict[str, Any]) -> list[exceptions.Entry]:
    tab = (settings.get("exceptions_tab") or "Exceptions").strip()
    return exceptions.parse(_optional_tab(settings, tab), tab)


def cash_tab(settings: dict[str, Any]) -> str:
    return (settings.get("cash_tab") or "Cash").strip()


def read_cash_values(settings: dict[str, Any]) -> list[list[Any]]:
    """The Cash tab as it shows (none when there's no such tab)."""
    return _optional_tab(settings, cash_tab(settings))


def read_cash(settings: dict[str, Any]):
    """The Cash tab's rows, as transactions of the Cash account."""
    return cashbook.parse(read_cash_values(settings))


def write_cash(settings: dict[str, Any], read: list[list[Any]], plan: dict[str, Any]) -> str:
    """Cash receipts onto the Cash tab: the reconciliation rows they change, then the new rows below the last one.
    Only if the tab is still as it was when the preview was made; each write names its cells, so a retry after a
    dropped connection writes the same cells again rather than adding rows twice."""
    tab = cash_tab(settings)
    now = read_cash_values(settings)
    if _plain(now) != _plain(read):
        raise StepError(f"The {tab} tab has changed since this preview was made, so the cash receipts weren't "
                        "added. Nothing was written: run Update budget again, then Write to sheet.")
    amount, note = cashreceipts.column(now, "amount"), (cashreceipts.column(now, "note")
                                                        if "note" in [str(c).strip().lower() for c in now[0]] else None)
    try:
        c = client(settings)
        for f in plan["fixes"]:
            _retry(lambda: c.write_rows(a1_range(tab, f"{amount}{f['row']}"), [[f["amount"] / 100]]))
            if note:
                _retry(lambda: c.write_rows(a1_range(tab, f"{note}{f['row']}"), [[f["note"]]]))
        if plan["add"]:
            first, width = len(now) + 1, max(len(r) for r in plan["add"])
            last = chr(ord("A") + width - 1)
            _retry(lambda: c.write_rows(a1_range(tab, f"A{first}:{last}{first + len(plan['add']) - 1}"),
                                        plan["add"]))
    except GoogleError as exc:
        raise StepError(f"Writing the cash receipts to the {tab} tab: {exc}") from None
    parts = [f"{len(plan['add'])} cash receipt{'s' * (len(plan['add']) != 1)}"] if plan["add"] else []
    if plan["fixes"]:
        parts.append(f"{len(plan['fixes'])} cash reconciliation{'s' * (len(plan['fixes']) != 1)} adjusted")
    return f"Added to the “{tab}” tab: " + ", ".join(parts)


def _plain(values: list[list[Any]]) -> list[list[str]]:
    """Rows compared as text, trailing blanks dropped."""
    out = []
    for row in values:
        cells = [str(c).strip() for c in row]
        while cells and not cells[-1]:
            cells.pop()
        out.append(cells)
    while out and not out[-1]:
        out.pop()
    return out


def _retry(write, tries: int = 3):
    """A write that names its cells, tried again after a server error or a dropped connection."""
    for n in range(tries):
        try:
            return write()
        except GoogleError as exc:
            if n == tries - 1 or any(w in str(exc) for w in ("refused access", "not found", "Tab not found")):
                raise  # a retry can't help these
            time.sleep(2 * (n + 1))


def read_timeline(settings: dict[str, Any], line_names: set[str]):
    """The TimeLine tab's rows, as transactions (the code's own rows from the last run among them)."""
    return ledger.parse(_optional_tab(settings, (settings.get("timeline_tab") or "TimeLine").strip()), line_names)


def read_savings(settings: dict[str, Any]) -> savings.Plan:
    """The Savings tab's typed part (columns L to O): stretch goal, start and qualified uses."""
    tab = (settings.get("savings_tab") or "Savings").strip()
    try:
        c = client(settings)
        if not any(t.get("title") == tab for t in c.tabs()):
            return savings.Plan()
        return savings.parse(c.get_values(a1_range(tab, savings.HAND_COLUMNS)))
    except GoogleError as exc:
        raise StepError(str(exc)) from None


def _as_text(cell: Any) -> Any:
    """Text starting with + ("+$47.00 ..."), which the sheet would take for a formula, kept as text; "+5" stays a
    number, and "=..." is a formula on purpose (TimeLine's Total)."""
    if isinstance(cell, str) and cell.startswith("+"):
        try:
            float(cell)
        except ValueError:
            return "'" + cell
    return cell


def _cells(rows: list[list]) -> list[list]:
    return [[_as_text(c) for c in r] for r in rows]


def write_columns(settings: dict[str, Any], title: str, columns: str, note: str, rows: list[list]) -> str:
    """Replace only ``columns`` (e.g. "A:J") of the tab ``title`` (created if missing) with a note line and
    ``rows``; the rest of the tab is left as it is."""
    first, last = columns.split(":")
    width = ord(last) - ord(first) + 1
    body = [[note] + [""] * (width - 1)] + [list(r)[:width] + [""] * (width - len(r)) for r in rows]
    try:
        c = client(settings)
        c.add_tab(title)
        c.clear(a1_range(title, columns))
        c.write_rows(a1_range(title, f"{first}1:{last}{len(body)}"), _cells(body))
    except GoogleError as exc:
        raise StepError(str(exc)) from None
    return f"Wrote the “{title}” tab"


def write_tab(settings: dict[str, Any], title: str, note: str | None, rows: list[list]) -> str:
    """Replace everything in the tab ``title`` (created if missing) with a note line (if any) and ``rows``."""
    width = max(len(r) for r in rows)
    body = ([[note] + [""] * (width - 1)] if note else []) + [list(r) + [""] * (width - len(r)) for r in rows]
    last_col = chr(ord("A") + width - 1)
    try:
        c = client(settings)
        c.add_tab(title)
        c.clear(a1_range(title))
        c.write_rows(a1_range(title, f"A1:{last_col}{len(body)}"), _cells(body))
    except GoogleError as exc:
        raise StepError(str(exc)) from None
    return f"Wrote {len(rows) - 1} rows to the “{title}” tab"


def note(through) -> str:
    now = datetime.now()
    return (f"Written by TaskDeck {mdy(now)} {now:%H:%M} from bank data through {mdy(through)}. "
            "This tab is replaced on every run: edit the SnapShot tab or rules.txt instead.")


def savings_note(through) -> str:
    now = datetime.now()
    return (f"Written by TaskDeck {mdy(now)} {now:%H:%M} from bank data through {mdy(through)}. Columns A-J are "
            "replaced on every run: type the stretch goal, the start and qualified uses in columns L-O.")

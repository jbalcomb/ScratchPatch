"""Where the row gets written.

The job talks to a :class:`SheetBackend`, so the way it reaches Google can change
without touching the job:

* ``service_account`` (now): the service-account key is stored on the phone and
  the phone calls the Sheets API directly.
* ``oauth`` (planned): sign in with the user's Google account on the phone.

The AI Workstation only parses logs; it never writes to the sheet.
"""

from __future__ import annotations

from typing import Any, Protocol

from taskdeck.core import NeedsConfirmation, StepError
from taskdeck.shared.google import (
    GoogleError, ServiceAccountCredentials, ServiceAccountKey, SheetsClient, a1_range, key_problems,
)

from . import checks
from .reconcile import differences, find_date, last_filled_row, parse_date, session_of
from .record import build_row, column_letter, header_problems

RECONCILE_TITLE = "Reconcile Daily Log sheet"


class SheetBackend(Protocol):
    def rows(self) -> list[list[Any]]:
        """The whole tab as stored (row 1 = headers); trailing empty rows are left off."""

    def write(self, first_row: int, rows: list[list[Any]]) -> None:
        """Overwrite rows starting at ``first_row`` (1-based); "" clears a cell."""

    def backup(self, title: str) -> None:
        """Copy the tab to a new tab called ``title``."""

    def replace_tab(self, title: str, rows: list[list[Any]], marks: list[tuple[int, int]], note: str) -> None:
        """Make tab ``title`` hold exactly ``rows`` (creating it if needed), the cells in ``marks``
        ((row, column), 0-based) in grey italics, and ``note`` on A1."""


class ServiceAccountBackend:
    def __init__(self, key_json: str, sheet_id: str, tab: str, timeout: float = 30):
        key = ServiceAccountKey.from_json(key_json)
        key.check()
        self.client = SheetsClient(ServiceAccountCredentials(key), sheet_id, timeout=timeout)
        self.tab = tab

    def rows(self) -> list[list[Any]]:
        return self.client.get_values(a1_range(self.tab), raw=True)

    def write(self, first_row: int, rows: list[list[Any]]) -> None:
        width = max(len(r) for r in rows)
        last = first_row + len(rows) - 1
        self.client.write_rows(a1_range(self.tab, f"A{first_row}:{column_letter(width)}{last}"),
                               [list(r) + [""] * (width - len(r)) for r in rows])

    def backup(self, title: str) -> None:
        self.client.duplicate_tab(self.tab, title)

    def replace_tab(self, title: str, rows: list[list[Any]], marks: list[tuple[int, int]], note: str) -> None:
        self.client.add_tab(title)
        self.client.clear(a1_range(title))
        width = max(len(r) for r in rows)
        self.client.write_rows(a1_range(title, f"A1:{column_letter(width)}{len(rows)}"),
                               [list(r) + [""] * (width - len(r)) for r in rows])
        sheet = self.client.tab_id(title)
        fields = "userEnteredFormat.textFormat.italic,userEnteredFormat.textFormat.foregroundColor"
        plain = {"italic": False, "foregroundColor": {"red": 0, "green": 0, "blue": 0}}
        grey = {"italic": True, "foregroundColor": {"red": 0.45, "green": 0.45, "blue": 0.45}}

        def cells(r0: int, r1: int, c0: int, c1: int) -> dict[str, int]:
            return {"sheetId": sheet, "startRowIndex": r0, "endRowIndex": r1, "startColumnIndex": c0, "endColumnIndex": c1}

        requests: list[dict[str, Any]] = [
            {"repeatCell": {"range": {"sheetId": sheet}, "cell": {"userEnteredFormat": {"textFormat": plain}},
                            "fields": fields}},
            {"repeatCell": {"range": cells(0, 1, 0, width), "fields": "userEnteredFormat.textFormat.bold",
                            "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}}}},
            {"updateSheetProperties": {"properties": {"sheetId": sheet, "gridProperties": {"frozenRowCount": 1}},
                                       "fields": "gridProperties.frozenRowCount"}},
            {"updateCells": {"range": cells(0, 1, 0, 1), "rows": [{"values": [{"note": note}]}], "fields": "note"}},
        ]
        requests += [{"repeatCell": {"range": cells(r, r + 1, c, c + 1), "fields": fields,
                                     "cell": {"userEnteredFormat": {"textFormat": grey}}}} for r, c in marks]
        self.client.batch_update(requests)


TAB = "Database"
RENAMED = {"Sheet1": TAB}  # the tab was renamed on 2026-12-05; a phone may still have the old name saved


def tab_name(settings: dict[str, Any]) -> str:
    return RENAMED.get(name := (settings.get("sheet_tab") or TAB).strip(), name)


def make_backend(settings: dict[str, Any], timeout: float = 30) -> SheetBackend:
    if not (settings.get("service_account_json") or "").strip():
        raise StepError("Add the Google service account key in this job's settings (the tune icon at the top).")
    if not (settings.get("sheet_id") or "").strip():
        raise StepError("Set the Sheet ID in this job's settings.")
    try:
        return ServiceAccountBackend(settings["service_account_json"], settings["sheet_id"].strip(),
                                     tab_name(settings), timeout=timeout)
    except GoogleError as exc:
        raise StepError(str(exc)) from None


setup_problems = key_problems  # offline check that the service-account key can be used


def read_checked(backend: SheetBackend) -> list[list[Any]]:
    """The tab's rows, after checking the headers. Raises StepError if they don't match."""
    values = backend.rows()
    problems = header_problems(values[0] if values else [])
    if problems:
        raise StepError("Sheet headers don’t match: " + "; ".join(problems))
    return values


def check_first(record: dict, values: list[list[Any]], name: str, mpg: float | None) -> None:
    """Before writing: the sanity checks against the sheet (the days before and after, the limits learned from
    it). Asks about any the preview didn't already show; "Save anyway" saves."""
    if record.get("_checked"):
        return
    shown = set(record.get("_warned") or [])
    new = [i for i in checks.record_issues(record, values, parse_date, mpg) if i.ident not in shown]
    if new:
        raise NeedsConfirmation(f"Check {name} before saving: " + " ".join(i.text for i in new),
                                "Save anyway", {**record, "_checked": True})


def save_record(record: dict, backend: SheetBackend, mpg: float | None = None) -> str:
    """Write the day's row below the last filled row, never a second row for the same date (or, on a split
    day, the same date and session).

    If the row is already there with the same values nothing is written; with different
    values the user is asked before that row is replaced. A split day's session 1 replaces a normal row for
    that date. Writes nothing if headers don't match.
    """
    try:
        values = read_checked(backend)
        day = parse_date(record.get("date"))
        if day is None:
            raise StepError("The row has no date, so it can't be checked against the sheet. Parse the log again.")
        row = build_row(record)
        session = record.get("session") or None
        same = find_date(values, day)
        if session:  # the same session, or a normal row for the day (saved before it was split)
            same = [n for n in same if session_of(values[n - 1]) == session
                    or (session == 1 and session_of(values[n - 1]) is None)]
        elif any(session_of(values[n - 1]) for n in same):
            raise StepError(f"{record['date']} is in the sheet as a split day (rows {', '.join(map(str, same))}). "
                            "Delete those rows to save it as one row.")
        name = record["date"] + (f" session {session}" if session else "")
        replace = record.get("_replace_row")
        if replace:
            if same != [replace]:
                raise StepError(f"Row {replace} changed since you were asked. Tap Save to sheet again.")
            backend.write(replace, [row])
            return f"Replaced row {replace} ({name})"
        if len(same) > 1:
            raise StepError(f"The sheet already has {len(same)} rows for {name} (rows "
                            f"{', '.join(map(str, same))}). Run “{RECONCILE_TITLE}” to clean them up, then save again.")
        if same:
            n = same[0]
            old = values[n - 1][:len(row)]
            # A cell that isn't written (None: e.g. no Active Hours in the log) isn't compared
            diff = differences(old, [old[i] if v is None and i < len(old) else v for i, v in enumerate(row)])
            if not diff:
                return f"Already in the sheet (row {n}); nothing changed"
            check_first(record, values, name, mpg)
            raise NeedsConfirmation(f"Row {n} already has {name}, with different values: "
                                    + "; ".join(diff) + ".", f"Replace row {n}",
                                    {**record, "_replace_row": n, "_checked": True})
        check_first(record, values, name, mpg)
        n = last_filled_row(values) + 1
        backend.write(n, [row])
        return f"Saved row for {name} (row {n})"
    except GoogleError as exc:
        raise StepError(str(exc)) from None

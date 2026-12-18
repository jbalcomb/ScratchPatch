"""Keeping the sheet tidy: one row per date (per session on a split day), no blank rows, in date order, complete rows.

Pure functions over the sheet's values (row 1 = headers). :func:`find_date` is used
when saving a new row; :func:`plan` works out what "Reconcile sheet" would change.

Empty cells: "-" means a value is known to be missing, which is fine. A calculated column
(:data:`record.DERIVED`) that is empty gets "-" if one of its inputs is "-", or its value if
all inputs are there. Any other empty cell is listed to check by hand.
"""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .record import COLUMNS, DERIVED, calculate, sheet_gas_fills

WIDTH = max(c.number for c in COLUMNS)
_LABELS = {c.number - 1: (c.header or c.label) for c in COLUMNS}
_INDEX = {c.field: c.number - 1 for c in COLUMNS}
_NAMES = {c.field: (c.header or c.label) for c in COLUMNS}
_SHORT = {c.field: c.short or c.label for c in COLUMNS}
LINE_CHARS = 34  # about one line of the preview's monospace text on a phone
# Columns typed in from the log that should never be left empty (gas columns: empty = no stop).
_INPUTS = [c.field for c in COLUMNS if c.header and not c.optional and c.field not in DERIVED]
_GAS = ("gas_at", "gas_after")


def parse_date(value: Any) -> date | None:
    """A date cell as the sheet shows it: 10/15/2026, 10/15/26 or 2026-10-15."""
    text = str(value or "").strip()
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})", text)
    if m:
        month, day, year = int(m[1]), int(m[2]), int(m[3])
        year += 2000 if year < 100 else 0
    else:
        m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
        if not m:
            return None
        year, month, day = int(m[1]), int(m[2]), int(m[3])
    try:
        return date(year, month, day)
    except ValueError:
        return None


def format_date(d: date) -> str:
    return f"{d.month}/{d.day}/{d.year}"


def is_sheet_date(value: Any) -> bool:
    """Shown the way the sheet's date format shows a real date (M/D/YYYY, leading zeros or not).
    Anything else (2026-10-18, 10/18/26) was most likely typed in as text."""
    return bool(re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", str(value or "").strip()))


def is_blank(cells: list[Any]) -> bool:
    return all(str(v).strip() == "" for v in cells)


def _key(i: int, value: Any) -> Any:
    """What a cell means, for comparing rows: "-" is empty, 52 == "52" == 52.0, 8:37 == 08:37."""
    text = str(value if value is not None else "").strip()
    if i == 0:
        return parse_date(text) or text
    if text in ("-", "—"):
        return ""
    try:
        return round(float(text.replace(",", "").lstrip("$")), 6)
    except ValueError:
        pass
    if re.fullmatch(r"\d{1,2}:\d{2}", text):
        return text.zfill(5)
    return text.lower()


def _text(value: Any) -> str:
    return str(value if value is not None else "").strip()


def _is_dash(value: Any) -> bool:
    return _text(value) in ("-", "—")


def complete_row(cells: list[Any]) -> tuple[list[Any], list[str], list[str]]:
    """Fill a row's empty calculated columns where possible.

    Returns (row, what was filled, short names of the empty cells to check by hand, in column order)."""
    cells = list(cells)
    filled_in: list[str] = []
    for target, inputs in DERIVED.items():
        if _text(cells[_INDEX[target]]):
            continue
        sources = inputs + (_GAS if target == "miles_driven" else ())
        if any(_is_dash(cells[_INDEX[f]]) for f in sources):
            cells[_INDEX[target]] = "-"
            filled_in.append(f"{_NAMES[target]} → - (an input is “-”)")
            continue
        value = calculate(target, {f: cells[_INDEX[f]] for f in sources})
        if value is not None:
            cells[_INDEX[target]] = value
            filled_in.append(f"{_NAMES[target]} → {value} (calculated)")
    empty = [_SHORT[f] for f in _INPUTS if not _text(cells[_INDEX[f]])]
    gas = [_text(cells[_INDEX[f]]) for f in _GAS]
    if any(gas) and not all(gas):  # one half of a gas stop
        empty += [_SHORT[f] for f, v in zip(_GAS, gas) if not v]
    elif all(gas) and not any(_is_dash(v) for v in gas) and sheet_gas_fills(*gas) is None:
        empty.append("a matching gas stop")  # the two gas columns list different numbers of stops
    return cells, filled_in, empty


def missing_line(n: int, d: date, names: list[str], lines: int = 2) -> str:
    """``Row 2 (9/3) Missing: Dep time, Dep mi, +3 more``, kept to ``lines`` lines on a phone."""
    head = f"Row {n} ({d.month}/{d.day}) Missing: "
    for shown in range(len(names), 0, -1):
        rest = len(names) - shown
        text = head + ", ".join(names[:shown]) + (f", +{rest} more" if rest else "")
        if len(textwrap.wrap("• " + text, LINE_CHARS)) <= lines:
            return text
    return head + f"{len(names)} fields"


def _cells(row: list[Any], width: int) -> list[Any]:
    return list(row) + [""] * (width - len(row))


def same_values(a: list[Any], b: list[Any]) -> bool:
    width = max(len(a), len(b), WIDTH)
    return all(_key(i, x) == _key(i, y) for i, (x, y) in enumerate(zip(_cells(a, width), _cells(b, width))))


def differences(old: list[Any], new: list[Any]) -> list[str]:
    """``["Earnings: 190 → 187.82", ...]`` for the cells that differ."""
    width = max(len(old), len(new), WIDTH)
    out = []
    for i, (x, y) in enumerate(zip(_cells(old, width), _cells(new, width))):
        if _key(i, x) != _key(i, y):
            out.append(f"{_LABELS.get(i, f'column {i + 1}')}: {_show(x)} → {_show(y)}")
    return out


def _show(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    return text if text else "(empty)"


def filled(cells: list[Any]) -> int:
    return sum(1 for i, v in enumerate(cells) if _key(i, v) != "")


def last_filled_row(values: list[list[Any]]) -> int:
    """1-based number of the last row with anything in it (1 if only headers)."""
    for i in range(len(values) - 1, -1, -1):
        if not is_blank(values[i]):
            return i + 1
    return 1


_SESSION = _INDEX["session"]


def session_of(cells: list[Any]) -> int | None:
    """The row's session number on a split day; None on a normal day."""
    value = cells[_SESSION] if _SESSION < len(cells) else ""
    try:
        return int(float(str(value).strip()))
    except ValueError:
        return None


def find_date(values: list[list[Any]], d: date) -> list[int]:
    """Row numbers (1-based) of the data rows dated ``d``."""
    return [i + 1 for i, row in enumerate(values[1:], start=1) if row and parse_date(row[0]) == d]


@dataclass
class Plan:
    rows: list[list[Any]]  # the data rows (from row 2) as they should be
    span: int  # last row number currently used; rows 2..span get rewritten
    width: int
    changes: list[str] = field(default_factory=list)  # what applying the plan would do
    remarks: list[str] = field(default_factory=list)  # things to check by hand; not changed

    @property
    def changed(self) -> bool:
        return bool(self.changes)


def plan(values: list[list[Any]]) -> Plan:
    """Work out the tidy version of the sheet: blank rows dropped, one row per date
    (the most complete one, or the later one if equally complete), dates not in the
    sheet's M/D/YYYY form rewritten, sorted by date. Rows without a readable date are kept, at the end."""
    span = last_filled_row(values)
    width = max([WIDTH] + [len(r) for r in values[:span]])
    data = [(n, _cells(values[n - 1], width)) for n in range(2, span + 1)]
    notes: list[str] = []

    blank = [n for n, cells in data if is_blank(cells)]
    if blank:
        notes.append(f"Remove {len(blank)} blank row{'s' * (len(blank) != 1)} ({_ranges(blank)}).")

    by_date: dict[tuple[date, int], list[tuple[int, list[Any]]]] = {}
    undated: list[tuple[int, list[Any]]] = []
    for n, cells in data:
        if is_blank(cells):
            continue
        d = parse_date(cells[0])
        if d is None:
            undated.append((n, cells))
        else:  # a split day has one row per session
            by_date.setdefault((d, session_of(cells) or 0), []).append((n, cells))

    kept: list[tuple[date, int, list[Any]]] = []
    for (d, session), group in by_date.items():
        day = format_date(d) + (f" session {session}" if session else "")
        best_n, best = max(group, key=lambda item: (filled(item[1]), item[0]))
        # Of identical copies keep the first, which is usually the one typed in by hand.
        best_n, best = next((n, cells) for n, cells in group if same_values(cells, best))
        for n, cells in group:
            if n == best_n:
                continue
            if same_values(cells, best):
                notes.append(f"Remove row {n}: a duplicate of row {best_n} ({day}).")
            else:
                notes.append(f"Remove row {n}: another row for {day} that differs from row {best_n}, "
                             f"which is kept as the more complete one ({'; '.join(differences(cells, best))}).")
        if not is_sheet_date(best[0]):
            notes.append(f"Row {best_n}: write the date “{str(best[0]).strip()}” as {format_date(d)}.")
            best = [format_date(d)] + best[1:]
        kept.append((d, best_n, best))

    remarks: list[str] = []
    for idx, (d, n, cells) in sorted(enumerate(kept), key=lambda item: item[1][1]):  # in sheet order
        completed, filled_in, empty = complete_row(cells)
        if filled_in:
            notes.append(f"Row {n} ({format_date(d)}): " + "; ".join(filled_in) + ".")
        if empty:
            remarks.append(missing_line(n, d, empty))
        kept[idx] = (d, n, completed)

    in_order = [n for _, n, _ in sorted(kept, key=lambda k: k[1])]
    kept.sort(key=lambda k: (k[0], session_of(k[2]) or 0, k[1]))
    if [n for _, n, _ in kept] != in_order:
        notes.append("Put the rows in date order.")
    if undated and kept and notes:
        notes.append(f"Move the row{'s' * (len(undated) != 1)} without a readable date to the end.")
    remarks += [f"Row {n} has no readable date (“{str(cells[0]).strip()}”); fix it by hand." for n, cells in undated]

    rows = [cells for _, _, cells in kept] + [cells for _, cells in undated]
    return Plan(rows, span, width, notes, remarks)


def _ranges(numbers: list[int]) -> str:
    """[3, 4, 5, 9] -> "rows 3–5, 9"."""
    parts, start = [], None
    for i, n in enumerate(numbers):
        if start is None:
            start = n
        if i + 1 == len(numbers) or numbers[i + 1] != n + 1:
            parts.append(str(start) if start == n else f"{start}–{n}")
            start = None
    return ("row " if len(numbers) == 1 else "rows ") + ", ".join(parts)

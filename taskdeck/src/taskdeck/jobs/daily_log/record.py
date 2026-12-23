"""Normalization, calculations and the sheet column map for the daily log.

Everything here is pure (no I/O). The model only extracts raw values; all
arithmetic happens in these functions.

To add a note type: add the key to the prompt in ``extract.py``, compute it in
:func:`build_record`, and add one :class:`Column` to :data:`COLUMNS` (plus the
header in the sheet).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any


@dataclass(frozen=True)
class Column:
    number: int  # 1-based sheet column
    header: str | None  # required row-1 header; None = not checked
    field: str  # key in the record
    label: str  # shown in the preview
    optional: bool = False  # missing value is normal (not listed under "Not found")
    short: str = ""  # for compact lists on a phone screen (e.g. the reconcile "Missing:" lines)
    keep: bool = False  # no value: saving leaves the sheet's cell as it is (it may have been typed in by hand)


# The single source of truth for the sheet layout: validates headers and builds the row.
COLUMNS: tuple[Column, ...] = (
    Column(1, None, "date", "Date"),
    Column(2, "Departure Time", "departure_time", "Departure time", short="Dep time"),
    Column(3, "Departure Mileage", "departure_mileage", "Departure mileage", short="Dep mi"),
    Column(4, "Online Time", "online_time", "Online time", short="Online"),
    Column(5, "Offline Time", "offline_time", "Offline time", short="Offline"),
    Column(6, "Arrival Time", "arrival_time", "Arrival time", short="Arr time"),
    Column(7, "Arrival Mileage", "arrival_mileage", "Arrival mileage", short="Arr mi"),
    Column(8, "Batch Count", "batches", "Batch count", short="Batches"),
    Column(9, "Order Count", "orders", "Order count", short="Orders"),
    Column(10, "Earnings", "earnings", "Earnings", short="Earnings"),
    Column(11, "Online Hours", "online_hours", "Online hours", short="Online hrs"),
    Column(12, "Onclock Hours", "onclock_hours", "Onclock hours", short="Onclock hrs"),
    Column(13, "Gas At Mileage", "gas_at", "Gas at mileage", optional=True, short="Gas at"),
    Column(14, "Post-Gas Mileage", "gas_after", "Post-gas mileage", optional=True, short="Gas after"),
    Column(15, "Miles Driven", "miles_driven", "Miles driven", short="Miles"),
    Column(16, "Active Hours", "active_hours", "Active hours", optional=True, short="Active", keep=True),
    Column(17, "Session", "session", "Session", optional=True, short="Session"),
    # Gas bought outside a shift ("44 → 142"): not part of the day's Miles Driven, but it explains the range
    # going up between one day's end and the next day's start (see checks.py).
    Column(18, "Gas Before Shift", "gas_before_shift", "Gas before shift", optional=True, short="Gas before",
           keep=True),
    Column(19, "Gas After Shift", "gas_after_shift", "Gas after shift", optional=True, short="Gas after shift",
           keep=True),
)


def num(v: Any) -> int | float | None:
    """Parse a number, ignoring ``$`` and thousands separators. Whole numbers become ints."""
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(str(v).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    return int(f) if f == int(f) else round(f, 2)


def norm_time(v: Any) -> str | None:
    """``"10:38"``, ``"2146"`` or ``"938"`` -> ``"HH:MM"``; anything else -> None."""
    if v is None:
        return None
    digits = re.sub(r"\D", "", str(v))
    if len(digits) in (3, 4):
        digits = digits.zfill(4)
        h, m = int(digits[:2]), int(digits[2:])
        if h < 24 and m < 60:
            return f"{h:02d}:{m:02d}"
    return None


def resolve_date(month: Any, day: Any, today: date | None = None) -> str | None:
    """The log has no year: use this year, or last year if that is more than 7 days ahead."""
    today = today or date.today()
    try:
        m, d = int(month), int(day)
    except (TypeError, ValueError):
        return None
    for year in (today.year, today.year - 1):
        try:
            candidate = date(year, m, d)
        except ValueError:  # e.g. Feb 29 in a non-leap year: try the other year
            continue
        if candidate <= today + timedelta(days=7):
            return candidate.strftime("%m/%d/%Y")
    return None


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_WEEKDAYS = r"(?:mon|tue|tues|wed|thu|thur|thurs|fri|sat|sun)(?:day|nesday|sday|urday)?"
# What's left after the date, meaning "I didn't work that day".
DAY_OFF_WORDS = {"off"}
_DATE_START = re.compile(r"^\s*(?:" + _WEEKDAYS + r"\b\.?,?\s*)?(?:\d{1,2}[/-]\d{1,2}\b|(?:"
                         + "|".join(_MONTHS) + r")[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?\b)", re.I)


def split_logs(text: str) -> list[str]:
    """Several days pasted at once, separated by a blank line (Enter twice). A blank line only starts a new
    log when what follows starts with a date (every log does), so a blank line inside one log doesn't split it."""
    logs: list[str] = []
    for chunk in re.split(r"\n[ \t]*\n", text.strip()):
        chunk = chunk.strip()
        if not chunk:
            continue
        if logs and not _DATE_START.match(chunk):
            logs[-1] += "\n\n" + chunk
        else:
            logs.append(chunk)
    return logs


def day_off_record(text: str, today: date | None = None) -> dict[str, Any] | None:
    """A log that is only a date and "Off" (e.g. "12/3 Off", "Wed Dec 3 - off"): the date, and "-" in
    every other column (a known-missing value; see reconcile). None for anything else, which goes to the model.
    Decided here, not by the model, so it always works, even with no model reachable."""
    t = " ".join(text.lower().replace("\u2019", "'").split())
    when = None
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", t)
    if m:
        month, day, year = m.group(1), m.group(2), m.group(3)
    else:
        m = re.search(r"\b(" + "|".join(_MONTHS) + r")[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b", t)
        if not m:
            return None
        month, day, year = str(_MONTHS.index(m.group(1)) + 1), m.group(2), m.group(3)
    if year:
        try:
            when = date(int(year) + (2000 if len(year) == 2 else 0), int(month), int(day)).strftime("%m/%d/%Y")
        except ValueError:
            return None
    else:
        when = resolve_date(month, day, today)
    if not when:
        return None
    rest = t[:m.start()] + " " + t[m.end():]
    rest = re.sub(r"\b" + _WEEKDAYS + r"\b\.?", " ", rest)
    rest = " ".join(re.sub(r"[^a-z' ]+", " ", rest).split())
    if rest not in DAY_OFF_WORDS:
        return None
    weekday = re.search(r"\b" + _WEEKDAYS + r"\b", t)
    return {**{c.field: "-" for c in COLUMNS}, "date": when, "session": None, "gas_before_shift": None,
            "gas_after_shift": None, "weekday": weekday.group(0) if weekday else None, "fuel": []}


def active_hours(minutes: Any) -> str | None:
    """Instacart's time on batches, from the model's minutes, as the sheet shows it: 504 -> "8:24"."""
    m = num(minutes)
    if m is None or m <= 0 or m != int(m):
        return None
    return f"{int(m) // 60}:{int(m) % 60:02d}"


def hours_between(start: str | None, end: str | None) -> float | None:
    """Hours from start to end, rounded to 2 decimals; a negative span crossed midnight."""
    if not start or not end:
        return None
    fmt = "%H:%M"
    h = (datetime.strptime(end, fmt) - datetime.strptime(start, fmt)).total_seconds() / 3600
    if h < 0:
        h += 24
    return round(h, 2)


def miles_driven(start: float | None, end: float | None, fills: list[dict]) -> int | float | None:
    """Range burned: restart from the post-fill range after each gas stop."""
    if start is None or end is None:
        return None
    total, prev = 0, start
    for f in fills:
        total += prev - f["at"]
        prev = f["after"]
    total += prev - end
    return num(total) if total >= 0 else None  # negative: a gas stop isn't in the log


# Calculated columns and the columns they are calculated from (the gas columns also feed
# Miles Driven when there was a gas stop). Used to check and complete rows already in the sheet.
DERIVED: dict[str, tuple[str, ...]] = {
    "online_hours": ("online_time", "offline_time"),
    "onclock_hours": ("departure_time", "arrival_time"),
    "miles_driven": ("departure_mileage", "arrival_mileage"),
}


def calculate(field: str, values: dict[str, Any]) -> int | float | None:
    """A calculated column from sheet cells (``values`` by record field), or None if it can't be."""
    if field in ("online_hours", "onclock_hours"):
        start, end = DERIVED[field]
        return hours_between(norm_time(values.get(start)), norm_time(values.get(end)))
    if field == "miles_driven":
        fills = sheet_gas_fills(values.get("gas_at"), values.get("gas_after"))
        if fills is None:
            return None
        return miles_driven(num(values.get("departure_mileage")), num(values.get("arrival_mileage")), fills)
    raise KeyError(field)


def sheet_gas_fills(at: Any, after: Any) -> list[dict] | None:
    """The gas columns as written to the sheet ("32, 40" / "540, 520"); None if they don't pair up."""
    ats = [num(x) for x in str(at if at is not None else "").split(",") if x.strip()]
    afters = [num(x) for x in str(after if after is not None else "").split(",") if x.strip()]
    if len(ats) != len(afters) or None in ats or None in afters:
        return None
    return [{"at": a, "after": b} for a, b in zip(ats, afters)]


def gas_fills(raw: Any, session: int | None = None) -> list[dict]:
    """The model's fill-ups; with ``session``, only those in that session (a fill-up without one is in the first)."""
    fills = []
    for f in raw or []:
        if not isinstance(f, dict):
            continue
        at, after = num(f.get("at")), num(f.get("after"))
        if at is None or after is None:
            continue
        if session is not None and (num(f.get("session")) or 1) != session:
            continue
        fills.append({"at": at, "after": after})
    return fills


def off_shift(raw: Any, when: str) -> list[dict]:
    """The model's fill-ups outside the shift (``when``: "before" or "after")."""
    return [f for f in gas_fills([f for f in raw or [] if isinstance(f, dict) and str(f.get("when")).lower() == when])]


def fuel(raw: dict) -> list[dict]:
    """Every fill-up the log gives an amount for, for the sanity check against mpg (not written to the sheet)."""
    out = []
    for f in list(raw.get("gas_fills") or []) + list(raw.get("off_shift_gas") or []):
        if isinstance(f, dict) and num(f.get("cost")) and num(f.get("at")) is not None and num(f.get("after")) is not None:
            out.append({"at": num(f["at"]), "after": num(f["after"]), "cost": num(f["cost"])})
    return out


def _arrows(fills: list[dict]) -> str | None:
    return ", ".join(f"{f['at']} → {f['after']}" for f in fills) or None


def build_record(raw: dict, today: date | None = None) -> dict[str, Any]:
    """Turn the model's raw extraction into the record shown in the preview and written to the sheet."""
    fills = gas_fills(raw.get("gas_fills"))
    dep_t, on_t = norm_time(raw.get("departure_time")), norm_time(raw.get("online_time"))
    off_t, arr_t = norm_time(raw.get("offline_time")), norm_time(raw.get("arrival_time"))
    dep_m, arr_m = num(raw.get("departure_mileage")), num(raw.get("arrival_mileage"))
    return {
        "date": resolve_date(raw.get("month"), raw.get("day"), today),
        "departure_time": dep_t,
        "departure_mileage": dep_m,
        "online_time": on_t,
        "offline_time": off_t,
        "arrival_time": arr_t,
        "arrival_mileage": arr_m,
        "batches": num(raw.get("batches")),
        "orders": num(raw.get("orders")),
        "earnings": num(raw.get("earnings")),
        "online_hours": hours_between(on_t, off_t),
        "onclock_hours": hours_between(dep_t, arr_t),
        "gas_at": ", ".join(str(f["at"]) for f in fills) or None,
        "gas_after": ", ".join(str(f["after"]) for f in fills) or None,
        "miles_driven": miles_driven(dep_m, arr_m, fills),
        "active_hours": active_hours(raw.get("active_minutes")),
        "gas_before_shift": _arrows(off_shift(raw.get("off_shift_gas"), "before")),
        "gas_after_shift": _arrows(off_shift(raw.get("off_shift_gas"), "after")),
        # Not sheet columns: for the sanity checks (checks.py).
        "weekday": raw.get("weekday") if isinstance(raw.get("weekday"), str) else None,
        "fuel": fuel(raw),
    }


def breaks(raw: dict) -> list[dict]:
    """The times the driver went offline and came back online later the same day, in order."""
    out = []
    for b in raw.get("breaks") or []:
        if isinstance(b, dict):
            out.append({"offline_time": norm_time(b.get("offline_time")), "offline_mileage": num(b.get("offline_mileage")),
                        "online_time": norm_time(b.get("online_time")), "online_mileage": num(b.get("online_mileage"))})
    return out


def build_records(raw: dict, today: date | None = None) -> list[dict[str, Any]]:
    """One record for a normal day; one per session for a split day (the log went offline and back online).

    A split day's break is left out: a session that ends at a break has its offline time and range as its end
    ("-" for arrival time), and one that starts after a break has its back-online time and range as its start
    ("-" for departure time). Onclock hours and miles driven cover each session's own span. Instacart reports
    batches, orders, earnings and active hours for the whole day, so they go on the last session's row, "-" on
    the others."""
    gaps = breaks(raw)
    if not gaps:
        return [build_record(raw, today)]
    day = build_record(raw, today)
    n = len(gaps) + 1
    out = []
    for k in range(1, n + 1):
        first, last = k == 1, k == n
        before, after = (None if first else gaps[k - 2]), (None if last else gaps[k - 1])
        on_t = day["online_time"] if first else before["online_time"]
        off_t = day["offline_time"] if last else after["offline_time"]
        start_m = day["departure_mileage"] if first else before["online_mileage"]
        end_m = day["arrival_mileage"] if last else after["offline_mileage"]
        dep_t = day["departure_time"] if first else "-"
        arr_t = day["arrival_time"] if last else "-"
        fills = gas_fills(raw.get("gas_fills"), k)
        out.append({
            "date": day["date"],
            "departure_time": dep_t,
            "departure_mileage": start_m,
            "online_time": on_t,
            "offline_time": off_t,
            "arrival_time": arr_t,
            "arrival_mileage": end_m,
            "batches": day["batches"] if last else "-",
            "orders": day["orders"] if last else "-",
            "earnings": day["earnings"] if last else "-",
            "online_hours": hours_between(on_t, off_t),
            "onclock_hours": hours_between(day["departure_time"] if first else on_t,
                                           day["arrival_time"] if last else off_t),
            "gas_at": ", ".join(str(f["at"]) for f in fills) or None,
            "gas_after": ", ".join(str(f["after"]) for f in fills) or None,
            "miles_driven": miles_driven(start_m, end_m, fills),
            "active_hours": day["active_hours"] if last else "-",
            "session": k,
            "gas_before_shift": day["gas_before_shift"] if first else None,
            "gas_after_shift": day["gas_after_shift"] if last else None,
            "weekday": day["weekday"],
            "fuel": day["fuel"] if first else [],
        })
    return out


def mileage_warnings(record: dict) -> list[str]:
    """Mileage readings that can't be right, said before the row is saved."""
    out = []
    for f, label in (("departure_mileage", "Departure"), ("arrival_mileage", "Arrival")):
        value = record.get(f)
        if isinstance(value, (int, float)) and value > 999:
            out.append(f"{label} mileage {value:g} is more than a tank's range: “four hundred two” heard as 4002? "
                       "Fix it in the log and parse again.")
    dep, arr = record.get("departure_mileage"), record.get("arrival_mileage")
    if (isinstance(dep, (int, float)) and isinstance(arr, (int, float)) and arr > dep
            and not record.get("gas_at") and max(dep, arr) <= 999):
        out.append(f"The range went up ({dep:g} → {arr:g}) but the log has no gas stop, so Miles driven is left "
                   "empty. Add the gas stop to the log, or save as is and the Estimated tab estimates it.")
    return out


def display_value(field: str, value: Any) -> str:
    if value is None or value == "":
        return "—"
    if value == "-":  # known missing (e.g. a day off)
        return "-"
    if field == "earnings":
        return f"${float(value):,.2f}"
    return str(value)


def missing_fields(record: dict) -> list[str]:
    return [c.label for c in COLUMNS if not c.optional and record.get(c.field) in (None, "")]


def column_letter(n: int) -> str:
    out = ""
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def header_problems(actual: list[Any]) -> list[str]:
    """Compare sheet row 1 against :data:`COLUMNS`. Empty list means the layout is correct."""
    problems = []
    for c in COLUMNS:
        if c.header is None:
            continue
        found = str(actual[c.number - 1]).strip() if c.number - 1 < len(actual) else ""
        if found != c.header:
            problems.append(f"{column_letter(c.number)}1 should be “{c.header}” but is “{found}”")
    return problems


def build_row(record: dict) -> list[Any]:
    """The sheet row. None (writing leaves the cell alone) for a column not in :data:`COLUMNS`, or a ``keep``
    column without a value, e.g. Active Hours from a log without its line."""
    row: list[Any] = [None] * max(c.number for c in COLUMNS)
    for c in COLUMNS:
        value = record.get(c.field)
        row[c.number - 1] = (None if c.keep else "") if value is None else value
    return row

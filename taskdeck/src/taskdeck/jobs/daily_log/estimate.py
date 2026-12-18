"""The Estimated tab: the Database tab's rows with the gaps filled in, for presentation.

The Database tab holds only values that were actually recorded (or calculated from recorded values).
Nothing estimated is ever written there. The Estimated tab is rebuilt from it each time the reconcile
job applies, so estimates improve as more days are logged, and editing the Database flows through.

How a gap is filled, from the Database's own recorded values only:
* a time from its partner time and the typical gap between them (the median over the days that
  recorded both): online = departure + gap, departure = online - gap, arrival = offline + gap, ...;
* or, better, from a recorded hours value: online time = offline time - online hours;
* the calculated columns (hours, miles driven) from the filled-in values;
* miles driven from on-clock hours and the typical miles per on-clock hour;
* a gas stop the log missed (the range went up, with no gas stop recorded): filled up to the typical
  post-gas range, at the range that makes the day's miles typical for its on-clock hours (no more than
  the departure range).
Odometer/range readings, counts and earnings are never estimated, nor a split day's "-" at a break.

Everything here is pure (no I/O).
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass, field
from typing import Any

from .record import COLUMNS, calculate, hours_between, norm_time, num, sheet_gas_fills

TAB = "Estimated"
MARK_HEADER = "Estimated"
NOTE = ("Made from the Database tab by “Reconcile Daily Log sheet” each time it applies. Edit the Database tab: "
        "changes here are overwritten. Grey italic = estimated; the last column lists what was estimated on that day.")
MIN_DAYS = 5  # fewer days with both values recorded: no typical gap, so no estimate
MAX_GAP = 180  # minutes; a longer gap between partner times is a typo, left out of the typical gap
MAX_MILES = 500  # a day's miles driven above this (or below 0) is a typo, left out of the typical rate
MAX_RANGE = 999  # the mileage columns are the car's remaining range, never more than this

_I = {c.field: c.number - 1 for c in COLUMNS}
_SHORT = {c.field: c.short or c.label for c in COLUMNS}

# (earlier time, later time): the gap is measured and filled in both directions.
PAIRS = (("departure_time", "online_time"), ("offline_time", "arrival_time"))
# Hours columns and the times they span: a recorded hours value pins down a missing end.
SPANS = {"online_hours": ("online_time", "offline_time"), "onclock_hours": ("departure_time", "arrival_time")}


@dataclass
class Typical:
    """What the estimates are based on, measured from the Database's recorded values."""
    gaps: dict[tuple[str, str], tuple[int, int]] = field(default_factory=dict)  # pair -> (median minutes, days)
    miles_per_hour: tuple[float, int] | None = None  # (median miles per on-clock hour, days)
    post_gas: tuple[int, int] | None = None  # (median range after filling up, stops)

    def lines(self) -> list[str]:
        out = []
        for (a, b), (gap, n) in self.gaps.items():
            out.append(f"{_SHORT[b]} = {_SHORT[a]} + {gap} min (typical of {n} days)")
        if self.miles_per_hour:
            rate, n = self.miles_per_hour
            out.append(f"Miles = {rate:g} per on-clock hour (typical of {n} days)")
        if self.post_gas:
            rng, n = self.post_gas
            out.append(f"A missed gas stop fills up to {rng} (typical of {n} stops)")
        return out


def _text(v: Any) -> str:
    return str(v if v is not None else "").strip()


def _known(v: Any) -> bool:
    return _text(v) not in ("", "-", "—")


def _minutes(v: Any) -> int | None:
    t = norm_time(_text(v)) if _known(v) else None
    return int(t[:2]) * 60 + int(t[3:]) if t else None


def _clock(minutes: int) -> str:
    minutes %= 24 * 60
    return f"{minutes // 60}:{minutes % 60:02d}"  # as the sheet shows times: 8:58, 16:04


def _cell(row: list[Any], f: str) -> Any:
    i = _I[f]
    return row[i] if i < len(row) else ""


def typical(rows: list[list[Any]]) -> Typical:
    """The typical gaps and rate, from the data rows (row 2 on) as recorded."""
    out = Typical()
    for a, b in PAIRS:
        gaps = []
        for row in rows:
            x, y = _minutes(_cell(row, a)), _minutes(_cell(row, b))
            if x is not None and y is not None:
                gap = (y - x) % (24 * 60)
                if gap <= MAX_GAP:
                    gaps.append(gap)
        if len(gaps) >= MIN_DAYS:
            out.gaps[(a, b)] = (round(statistics.median(gaps)), len(gaps))
    rates = []
    for row in rows:
        miles, hours = num(_cell(row, "miles_driven")), num(_cell(row, "onclock_hours"))
        if _known(_cell(row, "miles_driven")) and miles is not None and 0 < miles <= MAX_MILES and hours:
            rates.append(miles / hours)
    if len(rates) >= MIN_DAYS:
        out.miles_per_hour = (round(statistics.median(rates), 1), len(rates))
    after = [a["after"] for row in rows for a in (sheet_gas_fills(_cell(row, "gas_at"), _cell(row, "gas_after")) or [])]
    if len(after) >= MIN_DAYS:
        out.post_gas = (round(statistics.median(after)), len(after))
    return out


def missed_gas_stop(row: list[Any]) -> bool:
    """The range went up during the day, but no gas stop is recorded."""
    dep, arr = num(_cell(row, "departure_mileage")), num(_cell(row, "arrival_mileage"))
    gas = [_cell(row, "gas_at"), _cell(row, "gas_after")]
    return (_known(_cell(row, "departure_mileage")) and _known(_cell(row, "arrival_mileage"))
            and dep is not None and arr is not None and arr > dep and not any(_known(g) for g in gas))


def worked(row: list[Any]) -> bool:
    """A day with work in it: any time recorded, or earnings. A day off ("-" everywhere) gets no estimates."""
    times = ("departure_time", "online_time", "offline_time", "arrival_time")
    return any(_minutes(_cell(row, f)) is not None for f in times) or bool(num(_cell(row, "earnings")))


def fill(row: list[Any], width: int, how: Typical) -> tuple[list[Any], list[str]]:
    """One Database row with its gaps filled: (the row, the fields estimated, in column order)."""
    row = list(row) + [""] * (width - len(row))
    if not worked(row):
        return row, []
    estimated: list[str] = []
    split = bool(num(_cell(row, "session")))  # a split day's "-" times mark the break: never estimated

    def put(f: str, value: Any) -> None:
        if split and _text(row[_I[f]]) in ("-", "—"):
            return
        row[_I[f]] = value
        estimated.append(f)

    for _ in range(2):  # a filled time can complete another pair
        # A recorded hours value pins down a missing end exactly.
        for hours_f, (start, end) in SPANS.items():
            hours = num(_cell(row, hours_f)) if _known(_cell(row, hours_f)) and hours_f not in estimated else None
            s, e = _minutes(_cell(row, start)), _minutes(_cell(row, end))
            if hours is None or (s is None) == (e is None):
                continue
            if s is None:
                put(start, _clock(e - round(hours * 60)))
            else:
                put(end, _clock(s + round(hours * 60)))
        for (a, b), (gap, _) in how.gaps.items():
            x, y = _minutes(_cell(row, a)), _minutes(_cell(row, b))
            if x is not None and y is None:
                put(b, _clock(x + gap))
            elif y is not None and x is None:
                put(a, _clock(y - gap))

    # Calculated columns from the filled-in times, where the Database couldn't calculate them.
    for hours_f, (start, end) in SPANS.items():
        if not _known(_cell(row, hours_f)) and (start in estimated or end in estimated):
            value = hours_between(norm_time(_text(_cell(row, start))), norm_time(_text(_cell(row, end))))
            if value is not None:
                put(hours_f, value)
    hours = num(_cell(row, "onclock_hours")) if _known(_cell(row, "onclock_hours")) else None
    if (missed_gas_stop(row) and how.post_gas and how.miles_per_hour and hours
            and not _known(_cell(row, "miles_driven"))):
        dep, arr = num(_cell(row, "departure_mileage")), num(_cell(row, "arrival_mileage"))
        after = max(how.post_gas[0], arr)
        at = min(dep, max(0, round(dep + after - arr - how.miles_per_hour[0] * hours)))
        put("gas_at", at)
        put("gas_after", after)
        put("miles_driven", dep - at + after - arr)
    if not _known(_cell(row, "miles_driven")):
        value = None
        if _known(_cell(row, "departure_mileage")) and _known(_cell(row, "arrival_mileage")):
            value = calculate("miles_driven", {f: _cell(row, f) for f in
                                               ("departure_mileage", "arrival_mileage", "gas_at", "gas_after")})
        if value is None and how.miles_per_hour and hours:
            value = round(how.miles_per_hour[0] * hours)
        if value is not None:
            put("miles_driven", value)
    order = [c.field for c in COLUMNS]
    return row, sorted(estimated, key=order.index)


@dataclass
class Sheet:
    rows: list[list[Any]]  # header row first, then one row per day; the last column lists the estimates
    marks: list[tuple[int, int]]  # (row, column), 0-based, of the estimated cells
    how: Typical

    @property
    def count(self) -> int:
        return len(self.marks)

    @property
    def days(self) -> int:
        return len({r for r, _ in self.marks})


def build(header: list[Any], rows: list[list[Any]]) -> Sheet:
    """The Estimated tab from the Database's header row and (tidy) data rows."""
    width = max([len(header), max(c.number for c in COLUMNS)] + [len(r) for r in rows])
    how = typical(rows)
    out = [list(header) + [""] * (width - len(header)) + [MARK_HEADER]]
    marks: list[tuple[int, int]] = []
    for row in rows:
        filled, estimated = fill(row, width, how)
        marks += [(len(out), _I[f]) for f in estimated]
        out.append(filled + [", ".join(_SHORT[f] for f in estimated)])
    return Sheet(out, marks, how)


def suspect_active_hours(header: list[Any], rows: list[list[Any]], first_row: int = 2) -> list[str]:
    """Active Hours (Instacart's time on batches) that equals the row's Online Hours was most likely
    copied from it: worth checking by hand."""
    names = [_text(h).lower() for h in header]
    if "active hours" not in names:
        return []
    col = names.index("active hours")
    out = []
    for n, row in enumerate(rows, start=first_row):
        active = num(row[col]) if col < len(row) else None
        online = num(_cell(row, "online_hours")) if _known(_cell(row, "online_hours")) else None
        if active is not None and online is not None and abs(active - online) < 0.005:
            out.append(f"Row {n} ({_text(row[0])}): Active Hours {active:g} is the same as Online Hours. "
                       "It's meant to be Instacart's time on batches.")
    return out


def suspect_miles(rows: list[list[Any]], first_row: int = 2) -> list[str]:
    out = []
    for n, row in enumerate(rows, start=first_row):
        if missed_gas_stop(row) and not any(_text(_cell(row, f)) for f in ("gas_at", "gas_after")):
            out.append(f"Row {n} ({_text(row[0])}): the range went up ({_text(_cell(row, 'departure_mileage'))} → "
                       f"{_text(_cell(row, 'arrival_mileage'))}) with no gas stop. Put the gas stop in, or “-” in both "
                       "gas columns if it's not known (the Estimated tab then estimates it).")
            continue
        for f in ("departure_mileage", "arrival_mileage"):
            if (num(_cell(row, f)) or 0) > MAX_RANGE:
                out.append(f"Row {n} ({_text(row[0])}): {_SHORT[f]} {_text(_cell(row, f))} is more than a tank's "
                           "range. Speech-to-text writing “four hundred two” as 4002?")
        miles = num(_cell(row, "miles_driven")) if _known(_cell(row, "miles_driven")) else None
        if miles is not None and not 0 <= miles <= MAX_MILES:
            out.append(f"Row {n} ({_text(row[0])}): Miles Driven {miles:g} can't be right. Check the mileage "
                       f"readings ({_text(_cell(row, 'departure_mileage'))} → {_text(_cell(row, 'arrival_mileage'))}).")
    return out

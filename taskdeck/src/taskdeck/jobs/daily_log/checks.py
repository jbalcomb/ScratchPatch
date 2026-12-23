"""Sanity checks on a day's values: do the times, mileage, hours and money fit together and fit the
driver's usual days?

Three places use them (see docs/jobs/daily_log.md, "Sanity checks"):

* the preview, for one parsed log (and the logs pasted with it), with the default limits: the sheet
  isn't read while parsing;
* Save to sheet, against the rows already in the sheet (the day before and after) and with limits
  learned from them; it asks before saving anything the preview didn't already warn about;
* Reconcile, over the whole sheet.

They only warn: a real day can fall outside a limit (a long rural batch), so the user can always go on.
A limit learned from the sheet is the middle of the recorded values with a margin (see :func:`learn`),
so it follows the driver's habits as days are logged; until there are enough days, a default is used.

The mileage columns are the car's remaining range (it goes down when driving and up at a fill-up), so
the range can't go up between one day's end and the next day's start unless gas was bought in between:
"Gas before shift" / "Gas after shift" in the log, columns R and S in the sheet.

Everything here is pure (no I/O).
"""

from __future__ import annotations

import math
import re
import statistics
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable, Mapping

from .record import COLUMNS, hours_between, norm_time, num, sheet_gas_fills

# ---- limits -------------------------------------------------------------------------------------------

MIN_DAYS = 15  # days with a value before a limit is learned from the sheet instead of the default
COVERAGE = 0.99  # the share of normal days a learned limit lets through
MIN_ACTIVE_DAYS = 20  # days with miles and Active Hours before miles per active hour is checked at all
FILL_AT_MAX = 120  # a fill-up when the range is above this isn't the driver's habit (well below 100): misheard?
FULL_TANK_MAX = 620  # the most range a full tank shows
PRICE_PER_GALLON = (2.50, 6.00)  # what a gas purchase's amount, mpg and range gained may imply
RANGE_TICK_UP = 3  # the range shown can creep up a mile or two overnight without gas
MAX_MILES = 500  # miles driven above this is a typo, left out when learning


@dataclass(frozen=True)
class Bounds:
    miles_per_hour: tuple[float, float] = (10.0, 30.0)  # per online hour (or on-the-clock hour)
    miles_per_active_hour: tuple[float, float] | None = None  # None: too few days with Active Hours
    minutes_to_online: tuple[float, float] = (5.0, 45.0)  # leaving home to going online
    per_order: tuple[float, float] = (7.0, 25.0)  # earnings per order, dollars
    errands_per_day: float = 100.0  # range used between shifts, per day
    learned: tuple[str, ...] = ()  # which limits came from the sheet


DEFAULT = Bounds()


def _pct(values: list[float], p: float) -> float:
    v = sorted(values)
    k = (len(v) - 1) * p
    lo = int(k)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def _t_quantile(p: float, df: int) -> float:
    """Student's t quantile, from the normal one (Cornish-Fisher expansion; within 0.1% of the exact value
    from 10 degrees of freedom up, e.g. 2.977 for p=0.995, df=14)."""
    z = statistics.NormalDist().inv_cdf(p)
    return (z + (z ** 3 + z) / (4 * df) + (5 * z ** 5 + 16 * z ** 3 + 3 * z) / (96 * df ** 2)
            + (3 * z ** 7 + 19 * z ** 5 + 17 * z ** 3 - 15 * z) / (384 * df ** 3))


def _limits(values: list[float], default: tuple[float, float]) -> tuple[tuple[float, float], bool]:
    """A prediction interval for the next day: where 99% of normal days fall, from the days so far.

    Worked out on the log scale (these rates and gaps are positive and skewed: a long day can be twice the
    usual, a short one never below 0) with Student's t, which allows for estimating the spread from few days:
    exp(mean ± t · sd · √(1 + 1/n)). Tested on the sheet's own days (2026-12-21): learned from 15 random
    days, it flagged 0–3% of the others (worst draws 3–6%, including real errors), where the 2nd–98th
    percentile + 20% it replaced flagged up to 11%. The default with fewer than MIN_DAYS values."""
    logs = [math.log(v) for v in values if v > 0]
    if len(logs) < MIN_DAYS:
        return default, False
    n = len(logs)
    mean, sd = statistics.fmean(logs), statistics.stdev(logs)
    width = _t_quantile(0.5 + COVERAGE / 2, n - 1) * sd * math.sqrt(1 + 1 / n)
    return (round(math.exp(mean - width), 1), round(math.exp(mean + width), 1)), True


# ---- one row or record, normalized ----------------------------------------------------------------------

_PAIR = re.compile(r"(\d+(?:\.\d+)?)\s*(?:→|->|-|to)\s*(\d+(?:\.\d+)?)")


def off_shift_fills(text: Any) -> list[dict] | None:
    """Columns R and S: ``"44 → 142"`` (several: ``"44 → 142, 30 → 590"``). [] when empty or "-", None when
    the cell has something that isn't such a pair."""
    s = str(text if text is not None else "").strip()
    if s in ("", "-", "—"):
        return []
    out = []
    for part in s.split(","):
        m = _PAIR.fullmatch(part.strip().split("(")[0].strip())
        if not m:
            return None
        out.append({"at": num(m.group(1)), "after": num(m.group(2))})
    return out


def format_fills(fills: Iterable[dict]) -> str | None:
    """For columns R and S: ``"44 → 142"``."""
    text = ", ".join(f"{f['at']} → {f['after']}" for f in fills)
    return text or None


def _minutes(value: Any) -> float | None:
    """Active Hours as recorded: "6:36" (h:mm) or, in some old rows, decimal hours ("4.78")."""
    s = str(value if value is not None else "").strip()
    m = re.fullmatch(r"(\d+):(\d{2})", s)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    hours = num(s)
    return hours * 60 if isinstance(hours, (int, float)) and hours > 0 else None


def _clock(t: str | None) -> int | None:
    return None if t is None else int(t[:2]) * 60 + int(t[3:])


@dataclass
class Day:
    """One row (or one session of a split day), from a record or from sheet cells."""
    label: str  # how messages name it: "9/15" or "9/13 session 2"
    when: date | None
    session: int | None
    departure: str | None
    online: str | None
    offline: str | None
    arrival: str | None
    start: float | None  # range when leaving (or back online after a break)
    end: float | None  # range when home (or going offline for a break)
    batches: float | None
    orders: float | None
    earnings: float | None
    online_hours: float | None
    onclock_hours: float | None
    miles: float | None
    active_minutes: float | None
    fills: list[dict]  # during the shift
    before: list[dict]  # bought before the shift (since the last one ended)
    after: list[dict]  # bought after the shift
    unknown_gas: bool = False  # "-" in Gas Before/After Shift: gas was bought outside the shift, readings not known
    costs: list[dict] = field(default_factory=list)  # fill-ups with an amount: {at, after, cost}
    weekday: str | None = None  # as written in the log's first line

    @property
    def split(self) -> bool:
        return bool(self.session)

    def hours(self) -> tuple[float | None, str]:
        """Hours worked and which kind: online (from the column or the times), else on the clock (leaving home
        to getting home, or to going offline when the arrival time isn't known)."""
        online = self.online_hours or hours_between(self.online, self.offline)
        if online:
            return online, "online"
        onclock = self.onclock_hours or hours_between(self.departure, self.arrival or self.offline)
        return (onclock, "on-the-clock") if onclock else (None, "")


def day_from(values: Mapping[str, Any], label: str, when: date | None) -> Day:
    """``values`` by record field: a parsed record, or a sheet row (see :func:`row_values`)."""
    t = {f: norm_time(values.get(f)) for f in ("departure_time", "online_time", "offline_time", "arrival_time")}
    fills = sheet_gas_fills(values.get("gas_at"), values.get("gas_after")) or []
    return Day(
        label=label, when=when, session=num(values.get("session")) or None,
        departure=t["departure_time"], online=t["online_time"], offline=t["offline_time"], arrival=t["arrival_time"],
        start=num(values.get("departure_mileage")), end=num(values.get("arrival_mileage")),
        batches=num(values.get("batches")), orders=num(values.get("orders")), earnings=num(values.get("earnings")),
        online_hours=num(values.get("online_hours")), onclock_hours=num(values.get("onclock_hours")),
        miles=num(values.get("miles_driven")), active_minutes=_minutes(values.get("active_hours")),
        fills=fills, before=off_shift_fills(values.get("gas_before_shift")) or [],
        after=off_shift_fills(values.get("gas_after_shift")) or [],
        unknown_gas=any(str(values.get(f) or "").strip() == "-" for f in ("gas_before_shift", "gas_after_shift")),
        costs=[f for f in values.get("fuel") or [] if isinstance(f, dict)],
        weekday=values.get("weekday") if isinstance(values.get("weekday"), str) else None,
    )


def row_values(cells: list[Any]) -> dict[str, Any]:
    """A sheet row as record fields."""
    return {c.field: (cells[c.number - 1] if c.number - 1 < len(cells) else "") for c in COLUMNS}


# ---- the checks ----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Issue:
    key: str  # what is checked, e.g. "miles per hour"
    text: str  # starts with the row it's about: "9/15: …" or "9/14 → 9/15: …"

    @property
    def ident(self) -> str:
        """The check and the row it's about, without the numbers (the limits differ between the preview and
        Save): a warning the preview showed isn't asked about again at Save."""
        return f"{self.key}@{self.text.split(': ', 1)[0]}"


def _hm(minutes: float) -> str:
    return f"{int(minutes) // 60}:{int(minutes) % 60:02d}"


def _times(day: Day) -> list[Issue]:
    steps = [(day.departure, "left home"), (day.online, "went online"), (day.offline, "went offline"),
             (day.arrival, "got home")]
    known = [(_clock(t), t, what) for t, what in steps if t]
    out = []
    for (a, ta, wa), (b, tb, wb) in zip(known, known[1:]):
        if b < a and not b < 5 * 60:  # after midnight (before 5:00) is the next morning
            out.append(Issue("time order", f"{day.label}: {wb} at {tb}, before {wa} at {ta}. A time misheard?"))
    return out


def _fill_issues(day: Day, fills: list[dict], what: str) -> list[Issue]:
    out = []
    for f in fills:
        at, after = f["at"], f["after"]
        if after <= at:
            out.append(Issue(f"{what} order", f"{day.label}: {what} at {at:g}, filled to {after:g}: the range should "
                                              "go up at a fill-up. Two readings swapped or misheard?"))
        if after > FULL_TANK_MAX:
            out.append(Issue(f"{what} full", f"{day.label}: {what} filled to {after:g}, more than a full tank "
                                             f"(about {FULL_TANK_MAX - 20}). Misheard?"))
        if at > FILL_AT_MAX:
            out.append(Issue(f"{what} high", f"{day.label}: {what} at {at:g}: you usually fill up well below 100. "
                                             "Misheard?"))
    return out


def _cost_issues(day: Day, mpg: float | None) -> list[Issue]:
    out = []
    if not mpg:
        return out
    low, high = PRICE_PER_GALLON
    for f in day.costs:
        cost, at, after = num(f.get("cost")), num(f.get("at")), num(f.get("after"))
        if not cost or at is None or after is None or after <= at:
            continue
        gained, lo, hi = after - at, cost / high * mpg, cost / low * mpg
        if not lo * 0.9 <= gained <= hi * 1.1:
            out.append(Issue("gas amount", f"{day.label}: ${cost:.2f} of gas at {mpg:g} mpg adds about {lo:.0f}–{hi:.0f} "
                                           f"miles of range, but {at:g} → {after:g} is {gained:g}. A reading or the "
                                           "amount misheard?"))
    return out


def day_issues(day: Day, bounds: Bounds = DEFAULT, mpg: float | None = None) -> list[Issue]:
    """Checks on one row (or session) by itself."""
    out = _times(day)
    if day.weekday and day.when:
        written = day.weekday.strip().lower()[:3]
        actual = day.when.strftime("%A")
        if written in ("mon", "tue", "wed", "thu", "fri", "sat", "sun") and written != actual.lower()[:3]:
            out.append(Issue("weekday", f"{day.label}: the log says {day.weekday.strip().capitalize()}, but "
                                        f"{day.when.month}/{day.when.day}/{day.when.year} is a {actual}. "
                                        "Which is right, the day or the date?"))
    if day.departure and day.online and not day.split:
        gap = (_clock(day.online) - _clock(day.departure)) % (24 * 60)
        lo, hi = bounds.minutes_to_online
        if not lo <= gap <= hi:
            out.append(Issue("minutes to online", f"{day.label}: online {gap} minutes after leaving home "
                                                  f"(usually {lo:g}–{hi:g}). A time misheard?"))
    hours, kind = day.hours()
    if day.miles is not None and day.miles > 0 and hours:
        rate = day.miles / hours
        lo, hi = bounds.miles_per_hour
        if not lo <= rate <= hi:
            out.append(Issue("miles per hour", f"{day.label}: {day.miles:g} miles in {hours:g} {kind} hours is "
                                               f"{rate:.0f} miles an hour (usually {lo:g}–{hi:g}). Check the mileage "
                                               "readings and gas stops."))
    if (bounds.miles_per_active_hour and day.miles and day.active_minutes and not day.split):
        rate = day.miles / (day.active_minutes / 60)
        lo, hi = bounds.miles_per_active_hour
        if not lo <= rate <= hi:
            out.append(Issue("miles per active hour", f"{day.label}: {day.miles:g} miles in {_hm(day.active_minutes)} "
                                                      f"active is {rate:.0f} miles an hour (usually {lo:g}–{hi:g}). "
                                                      "Check the mileage readings and gas stops."))
    if day.active_minutes and day.online_hours and not day.split and day.active_minutes > day.online_hours * 60 + 6:
        out.append(Issue("active over online", f"{day.label}: active {_hm(day.active_minutes)}, more than the "
                                               f"{day.online_hours:g} hours online. A time misheard?"))
    if day.orders and day.batches and day.orders < day.batches:
        out.append(Issue("orders and batches", f"{day.label}: {day.orders:g} orders in {day.batches:g} batches; every "
                                               "batch has at least one order. Swapped?"))
    if day.orders and day.earnings:
        per = day.earnings / day.orders
        lo, hi = bounds.per_order
        if not lo <= per <= hi:
            out.append(Issue("per order", f"{day.label}: ${day.earnings:,.2f} for {day.orders:g} orders is ${per:,.2f} "
                                          f"an order (usually ${lo:g}–${hi:g}). A misheard amount or count?"))
    out += _fill_issues(day, day.fills, "gas")
    out += _fill_issues(day, day.before, "gas before shift")
    out += _fill_issues(day, day.after, "gas after shift")
    out += _cost_issues(day, mpg)
    return out


def split_day_issues(sessions: list[Day]) -> list[Issue]:
    """A split day's Active Hours (on its last session) against its online hours in all sessions."""
    online = [s.online_hours for s in sessions]
    active = sessions[-1].active_minutes if sessions else None
    if active and online and all(h is not None for h in online) and active > sum(online) * 60 + 6:
        return [Issue("active over online", f"{sessions[-1].label}: active {_hm(active)}, more than the "
                                            f"{sum(online):g} hours online that day. A time misheard?")]
    return []


def between(earlier: Day, later: Day, bounds: Bounds = DEFAULT, middle: Iterable[Day] = ()) -> list[Issue]:
    """The range from one row's end to the next row's start (the next day, or the next session after a
    break). ``middle``: rows between them without readings (days off), whose gas columns still count."""
    if earlier.end is None or later.start is None:
        return []
    if earlier.unknown_gas or later.unknown_gas or any(d.unknown_gas for d in middle):
        return []  # gas was bought in between, but its readings aren't known
    bought = earlier.after + [f for d in middle for f in d.before + d.after] + later.before
    name = f"{earlier.label} → {later.label}"
    if bought:  # check each leg: down to the first fill-up, then from the last one down to the start
        if bought[0]["at"] > earlier.end + RANGE_TICK_UP or later.start > bought[-1]["after"] + RANGE_TICK_UP:
            return [Issue("between days", f"{name}: the range went from {earlier.end:g} to {later.start:g}, which "
                                          f"doesn't fit the gas logged in between ({format_fills(bought)}).")]
        return []
    if later.start > earlier.end + RANGE_TICK_UP:
        return [Issue("between days", f"{name}: the range went up ({earlier.end:g} → {later.start:g}) with no gas "
                                      "logged in between. Bought gas? Log it as “Gas before shift at …, filled to …” "
                                      "(“-” in Gas Before Shift if the readings aren't known). Otherwise a reading "
                                      "is misheard.")]
    days = max(1, (later.when - earlier.when).days) if earlier.when and later.when else 1
    used, most = earlier.end - later.start, bounds.errands_per_day * days
    if used > most:
        return [Issue("between days", f"{name}: the range dropped {used:g} ({earlier.end:g} → {later.start:g}) "
                                      f"between shifts, more than usual (up to {most:g}). A reading misheard, or "
                                      "driving not in the log?")]
    return []


# ---- learning the limits from the sheet ---------------------------------------------------------------------

def learn(days: list[Day]) -> Bounds:
    """The limits, from the sheet's recorded days (see :func:`_limits`)."""
    mph, mpa, to_online, per_order, errands = [], [], [], [], []
    for d in days:
        hours, _ = d.hours()
        if d.miles and 0 < d.miles <= MAX_MILES and hours:
            mph.append(d.miles / hours)
            if d.active_minutes and not d.split:
                mpa.append(d.miles / (d.active_minutes / 60))
        if d.departure and d.online and not d.split:
            to_online.append((_clock(d.online) - _clock(d.departure)) % (24 * 60))
        if d.orders and d.earnings:
            per_order.append(d.earnings / d.orders)
    ordered = [d for d in days if d.when]
    for a, b in zip(ordered, ordered[1:]):
        if (a.end is not None and b.start is not None and b.when and a.when and (b.when - a.when).days == 1
                and not (a.after or b.before) and 0 <= a.end - b.start):
            errands.append(a.end - b.start)
    learned = []
    mph_l, ok = _limits(mph, DEFAULT.miles_per_hour)
    learned += ["miles per hour"] * ok
    to_l, ok = _limits(to_online, DEFAULT.minutes_to_online)
    learned += ["minutes to online"] * ok
    order_l, ok = _limits(per_order, DEFAULT.per_order)
    learned += ["per order"] * ok
    mpa_l = None
    if len(mpa) >= MIN_ACTIVE_DAYS:
        mpa_l, _ = _limits(mpa, (0, 0))
        learned.append("miles per active hour")
    errands_l = DEFAULT.errands_per_day
    if len(errands) >= MIN_DAYS:
        # Most days use nothing between shifts, so the 98th percentile is too tight: it only widens the default.
        errands_l = round(max(_pct(errands, 0.98) * 1.2, DEFAULT.errands_per_day), 0)
        learned.append("errands per day")
    return Bounds(mph_l, mpa_l, to_l, order_l, errands_l, tuple(learned))


# ---- the whole sheet (Reconcile), and one record against it (Save) ---------------------------------------------

def sheet_days(values: list[list[Any]], parse_date) -> list[tuple[int, Day]]:
    """(row number, day) for the sheet's dated rows, in date (then session) order."""
    out = []
    for n, cells in enumerate(values[1:], start=2):
        when = parse_date(cells[0]) if cells else None
        if when is None:
            continue
        v = row_values(cells)
        session = num(v.get("session")) or None
        label = f"{when.month}/{when.day}" + (f" session {session:g}" if session else "")
        out.append((n, day_from(v, label, when)))
    out.sort(key=lambda item: (item[1].when, item[1].session or 0, item[0]))
    return out


def _worked(d: Day) -> bool:
    return d.start is not None or d.end is not None


def _sequence(days: list[Day], bounds: Bounds) -> list[Issue]:
    """``between`` for each row with readings and the next one, carrying days off in between. Skipped when a
    date in between has no row at all: nothing says whether gas was bought then."""
    out, last, middle = [], None, []
    for d in days:
        if not _worked(d):
            middle.append(d)
            continue
        if last is not None and _covered(last, d, middle):
            out += between(last, d, bounds, middle)
        last, middle = d, []
    return out


def _covered(earlier: Day, later: Day, middle: list[Day]) -> bool:
    if not (earlier.when and later.when):
        return False
    gap = (later.when - earlier.when).days
    return gap <= 1 or len({d.when for d in middle if d.when and earlier.when < d.when < later.when}) >= gap - 1


def sheet_issues(values: list[list[Any]], parse_date, mpg: float | None = None) -> list[str]:
    """Every check over the whole sheet, for Reconcile: ``Row 16 (9/15): …``."""
    rows = sheet_days(values, parse_date)
    bounds = learn([d for _, d in rows])
    number = {id(d): n for n, d in rows}
    out = []
    for n, d in rows:
        out += [f"Row {n}, {i.text}" for i in day_issues(d, bounds, mpg)]
    by_date: dict[date, list[Day]] = {}
    for _, d in rows:
        if d.split:
            by_date.setdefault(d.when, []).append(d)
    for sessions in by_date.values():
        out += [f"Row {number[id(sessions[-1])]}, {i.text}" for i in split_day_issues(sessions)]
    days = [d for _, d in rows]
    for issue in _sequence(days, bounds):
        out.append(issue.text)
    return out


def record_issues(record: Mapping[str, Any], values: list[list[Any]], parse_date,
                  mpg: float | None = None) -> list[Issue]:
    """One record about to be saved: by itself with the sheet's limits, and against the rows before and
    after it in the sheet (the same date's other sessions included)."""
    when = parse_date(record.get("date"))
    session = num(record.get("session")) or None
    label = (f"{when.month}/{when.day}" if when else "this day") + (f" session {session:g}" if session else "")
    me = day_from(record, label, when)
    rows = [d for _, d in sheet_days(values, parse_date)
            if not (d.when == when and (d.session or None) == session)
            and not (d.when == when and session == 1 and d.session is None)]  # the row this one replaces
    bounds = learn(rows)
    out = day_issues(me, bounds, mpg)
    key = (when, session or 0)
    earlier = [d for d in rows if (d.when, d.session or 0) < key]
    later = [d for d in rows if (d.when, d.session or 0) > key]
    out += _sequence([*_trailing(earlier), me], bounds)
    out += _sequence([me, *_leading(later)], bounds)
    return out


def _trailing(days: list[Day]) -> list[Day]:
    """The last row with readings and the days off after it."""
    for i in range(len(days) - 1, -1, -1):
        if _worked(days[i]):
            return days[i:]
    return []


def _leading(days: list[Day]) -> list[Day]:
    """The days off before the first row with readings, and that row."""
    for i, d in enumerate(days):
        if _worked(d):
            return days[:i + 1]
    return []


def paste_issues(records: list[Mapping[str, Any]], parse_date, mpg: float | None = None) -> list[Issue]:
    """For the preview: each parsed record by itself (default limits), a split day's sessions together, and
    the records pasted together, in order, against each other."""
    days = []
    for r in records:
        when = parse_date(r.get("date"))
        session = num(r.get("session")) or None
        label = (f"{when.month}/{when.day}" if when else "this day") + (f" session {session:g}" if session else "")
        days.append(day_from(r, label, when))
    out = [i for d in days for i in day_issues(d, DEFAULT, mpg)]
    sessions = [d for d in days if d.split]
    if sessions:
        out += split_day_issues(sessions)
    ordered = sorted((d for d in days if d.when), key=lambda d: (d.when, d.session or 0))
    out += _sequence(ordered, DEFAULT)
    return out

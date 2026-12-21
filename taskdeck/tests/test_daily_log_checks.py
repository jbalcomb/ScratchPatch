"""Daily Log sanity checks (checks.py): in the preview, at Save against the sheet, and in Reconcile."""

from datetime import date

import pytest

from taskdeck.core import NeedsConfirmation
from taskdeck.jobs import daily_log
from taskdeck.jobs.daily_log import checks, extract, reconcile, reconcile_job, sheets
from taskdeck.jobs.daily_log.record import COLUMNS, build_record, build_records

from test_daily_log import HEADERS, SETTINGS, FakeBackend, row

TODAY = date(2026, 12, 21)
parse_date = reconcile.parse_date


def raw(**changes):
    """A normal, believable day (9/14/2026, a Monday)."""
    base = {"weekday": "Monday", "month": 9, "day": 14, "departure_time": "15:45", "departure_mileage": 113,
            "online_time": "16:04", "offline_time": "20:30", "arrival_time": "20:55", "arrival_mileage": 44,
            "batches": 3, "orders": 5, "earnings": 40.13, "active_minutes": 168, "gas_fills": [], "breaks": [],
            "off_shift_gas": []}
    return {**base, **changes}


def texts(issues):
    return [i.text for i in issues]


# ---- one day by itself -----------------------------------------------------------------------------------

def test_a_normal_day_has_nothing_to_say():
    assert checks.paste_issues([build_record(raw(), TODAY)], parse_date) == []


def test_the_weekday_must_match_the_date():
    (issue,) = checks.paste_issues([build_record(raw(weekday="Sunday"), TODAY)], parse_date)
    assert "the log says Sunday, but 9/14/2026 is a Monday" in issue.text


def test_times_in_order_and_a_shift_past_midnight():
    issues = checks.paste_issues([build_record(raw(offline_time="12:01"), TODAY)], parse_date)
    (issue,) = [i for i in issues if i.key == "time order"]
    assert "went offline at 12:01, before went online at 16:04" in issue.text
    late = build_record(raw(offline_time="23:50", arrival_time="00:20"), TODAY)
    assert not [i for i in checks.paste_issues([late], parse_date) if i.key == "time order"]


def test_miles_per_hour_uses_the_times_when_the_hours_are_missing():
    # 9/15 as first entered: 142 -> 117 is 25 miles over 10:33 -> 17:00 (no arrival time, no hours)
    day = {"date": "09/15/2026", "departure_time": "10:33", "departure_mileage": 142, "offline_time": "17:00",
           "arrival_mileage": 117, "miles_driven": 25, "orders": 5, "earnings": 53.35, "batches": 3}
    (issue,) = checks.paste_issues([day], parse_date)
    assert "25 miles in 6.45 on-the-clock hours is 4 miles an hour" in issue.text


def test_a_misheard_amount_and_counts():
    issues = texts(checks.paste_issues([build_record(raw(earnings=4269, orders=5, batches=6), TODAY)], parse_date))
    assert any("$4,269.00 for 5 orders" in t for t in issues)
    assert any("5 orders in 6 batches" in t for t in issues)


def test_active_hours_over_online_hours():
    (issue,) = checks.paste_issues([build_record(raw(active_minutes=400), TODAY)], parse_date)
    assert "active 6:40, more than the 4.43 hours online" in issue.text


def test_fill_ups_must_make_sense():
    issues = texts(checks.paste_issues([build_record(raw(gas_fills=[{"at": 149, "after": 549}],
                                                         departure_mileage=160, arrival_mileage=480), TODAY)],
                                       parse_date))
    assert any("gas at 149: you usually fill up well below 100" in t for t in issues)
    issues = texts(checks.paste_issues([build_record(raw(gas_fills=[{"at": 549, "after": 49}]), TODAY)], parse_date))
    assert any("the range should go up at a fill-up" in t for t in issues)


def test_a_gas_amount_is_checked_against_the_mpg():
    good = raw(off_shift_gas=[{"when": "before", "at": 44, "after": 142, "cost": 11.03}], departure_mileage=142,
               arrival_mileage=73)
    assert checks.paste_issues([build_record(good, TODAY)], parse_date, mpg=37.4) == []
    bad = raw(off_shift_gas=[{"when": "before", "at": 44, "after": 300, "cost": 11.03}], departure_mileage=300,
              arrival_mileage=231)
    (issue,) = checks.paste_issues([build_record(bad, TODAY)], parse_date, mpg=37.4)
    assert "$11.03 of gas at 37.4 mpg adds about 69–165 miles of range, but 44 → 300 is 256" in issue.text
    assert checks.paste_issues([build_record(bad, TODAY)], parse_date) == []  # no mpg set: not checked


# ---- the log's off-shift gas --------------------------------------------------------------------------------

def test_the_prompt_asks_for_the_weekday_and_off_shift_gas():
    assert "weekday" in extract.PROMPT and "off_shift_gas" in extract.PROMPT
    assert '"Gas before shift at X, filled to Y, $Z"' in extract.PROMPT


def test_off_shift_gas_goes_in_columns_r_and_s_and_not_in_miles_driven():
    record = build_record(raw(off_shift_gas=[{"when": "before", "at": 44, "after": 142},
                                             {"when": "after", "at": 30, "after": 590}],
                              departure_mileage=142, arrival_mileage=73), TODAY)
    assert record["gas_before_shift"] == "44 → 142" and record["gas_after_shift"] == "30 → 590"
    assert record["miles_driven"] == 69 and record["gas_at"] is None


def test_a_split_day_puts_gas_before_on_the_first_session_and_after_on_the_last():
    split = raw(breaks=[{"offline_time": "17:30", "offline_mileage": 80, "online_time": "18:30", "online_mileage": 75}],
                off_shift_gas=[{"when": "before", "at": 40, "after": 113}, {"when": "after", "at": 44, "after": 560}])
    one, two = build_records(split, TODAY)
    assert (one["gas_before_shift"], one["gas_after_shift"]) == ("40 → 113", None)
    assert (two["gas_before_shift"], two["gas_after_shift"]) == (None, "44 → 560")


@pytest.mark.parametrize("cell,expected", [("44 → 142", [{"at": 44, "after": 142}]), ("44->142, 30 to 590",
                                           [{"at": 44, "after": 142}, {"at": 30, "after": 590}]),
                                           ("", []), ("-", []), ("about 40", None)])
def test_the_off_shift_columns_as_typed(cell, expected):
    assert checks.off_shift_fills(cell) == expected


# ---- against the sheet, at Save ----------------------------------------------------------------------------

def sheet_day(d, start, end, **cells):
    return row(date=d, departure_time="10:00", departure_mileage=start, online_time="10:18", offline_time="18:00",
               arrival_time="18:20", arrival_mileage=end, batches=4, orders=7, earnings=100, online_hours=7.7,
               onclock_hours=8.33, miles_driven=start - end, **cells)


def test_save_asks_when_the_range_went_up_overnight_then_saves_on_ok():
    backend = FakeBackend(HEADERS, sheet_day("9/13/2026", 300, 188))
    record = build_record(raw(departure_mileage=200, arrival_mileage=131), TODAY)  # 188 -> 200 with no gas
    with pytest.raises(NeedsConfirmation) as ask:
        sheets.save_record(record, backend)
    assert "9/13 → 9/14: the range went up (188 → 200) with no gas logged" in str(ask.value)
    assert ask.value.confirm_label == "Save anyway" and backend.writes == []
    assert sheets.save_record(ask.value.payload, backend) == "Saved row for 09/14/2026 (row 3)"


def test_gas_before_the_shift_explains_the_range_going_up():
    backend = FakeBackend(HEADERS, sheet_day("9/13/2026", 300, 88))
    record = build_record(raw(departure_mileage=180, arrival_mileage=111,
                              off_shift_gas=[{"when": "before", "at": 82, "after": 180}]), TODAY)
    assert sheets.save_record(record, backend) == "Saved row for 09/14/2026 (row 3)"
    assert backend.values[2][17] == "82 → 180"


def test_a_dash_in_the_gas_columns_means_gas_with_unknown_readings():
    backend = FakeBackend(HEADERS, sheet_day("9/13/2026", 300, 88))
    record = {**build_record(raw(departure_mileage=180, arrival_mileage=111), TODAY), "gas_before_shift": "-"}
    assert sheets.save_record(record, backend).startswith("Saved row")


def test_days_off_in_between_are_carried_but_missing_dates_skip_the_check():
    off = row(date="9/12/2026", **{c.field: "-" for c in COLUMNS if c.field not in ("date", "gas_before_shift",
                                                                                   "gas_after_shift")})
    record = build_record(raw(departure_mileage=200, arrival_mileage=131), TODAY)
    backend = FakeBackend(HEADERS, sheet_day("9/11/2026", 300, 188), off, row(date="9/13/2026"))
    with pytest.raises(NeedsConfirmation, match="9/11 → 9/14"):  # 9/12 and 9/13 are rows: still checked
        sheets.save_record(record, backend)
    gap = FakeBackend(HEADERS, sheet_day("9/1/2026", 300, 188))  # 9/2-9/13 have no rows: can't tell
    assert sheets.save_record(record, gap).startswith("Saved row")


def test_the_day_after_is_checked_too():
    backend = FakeBackend(HEADERS, sheet_day("9/15/2026", 142, 60))
    record = build_record(raw(), TODAY)  # ends at 44, 9/15 starts at 142
    with pytest.raises(NeedsConfirmation, match="9/14 → 9/15: the range went up"):
        sheets.save_record(record, backend)


def test_warnings_the_preview_showed_are_not_asked_again(monkeypatch):
    backend = FakeBackend(HEADERS)
    monkeypatch.setattr(sheets, "make_backend", lambda s: backend)
    monkeypatch.setattr(extract, "ask_model", lambda text, settings, **kw: (raw(earnings=4269), "Gemini"))
    monkeypatch.setattr(daily_log, "build_records", lambda r: build_records(r, TODAY))
    report = daily_log.PLUGIN.run({"log": "Monday September 14th"}, settings=SETTINGS)
    assert "$4,269.00 for 5 orders" in report.result.warning
    ok, message = daily_log.PLUGIN.try_commit(report.result.payload, SETTINGS)
    assert ok and message == "Saved row for 09/14/2026 (row 2)"


# ---- limits learned from the sheet, and Reconcile -----------------------------------------------------------

def test_limits_are_learned_once_there_are_enough_days():
    few = [checks.day_from(checks.row_values(sheet_day(f"9/{d}/2026", 300, 160)), "", date(2026, 9, d))
           for d in range(1, 5)]
    assert checks.learn(few) == checks.DEFAULT
    many = [checks.day_from(checks.row_values(sheet_day(f"9/{d}/2026", 300, 300 - 100 - d)), "", date(2026, 9, d))
            for d in range(1, 21)]
    learned = checks.learn(many)
    assert "miles per hour" in learned.learned and learned.miles_per_hour[0] > 10
    assert learned.errands_per_day >= checks.DEFAULT.errands_per_day  # only ever widened


def test_reconcile_lists_what_the_checks_find(monkeypatch):
    backend = FakeBackend(HEADERS, sheet_day("12/6/2026", 192, 26), sheet_day("12/7/2026", 547, 499))
    monkeypatch.setattr(sheets, "make_backend", lambda s, timeout=30: backend)
    report = reconcile_job.PLUGIN.run({}, settings=SETTINGS)
    assert report.ok, report.error
    assert "12/6 → 12/7: the range went up (26 → 547) with no gas logged" in report.result.text

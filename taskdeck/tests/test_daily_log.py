"""Daily Log → Sheet: acceptance criteria from the PRD (§8, §14). No model or Google needed."""

from datetime import date

import pytest

from taskdeck.core import NeedsConfirmation, StepError
from taskdeck.jobs import daily_log
from taskdeck.jobs.daily_log import extract, sheets
from taskdeck.jobs.daily_log.record import (
    COLUMNS, build_record, build_records, build_row, header_problems, hours_between, mileage_warnings, miles_driven, missing_fields,
    norm_time, num,
    resolve_date,
)

TODAY = date(2026, 10, 18)
SAMPLE_LOG = """Friday October 16th
Starting mileage 52 mi
Start time 10:38
Online at 11:00
Got gas at 32 miles
New miles 540 miles
Offline at 2146
13 orders for $187.82
Arrival time 2209
Ending mileage? 303"""

# What a well-behaved model returns for SAMPLE_LOG (note the raw 2146-style time and "$").
SAMPLE_RAW = {
    "month": 10, "day": 16, "departure_time": "10:38", "departure_mileage": 52, "online_time": "11:00",
    "offline_time": "2146", "arrival_time": "22:09", "arrival_mileage": 303, "batches": None, "orders": 13,
    "earnings": "$187.82", "gas_fills": [{"at": 32, "after": 540}],
}
HEADERS = [""] * 19
for _c in COLUMNS:
    HEADERS[_c.number - 1] = _c.header or ""



# ---- normalization ------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [("10:38", "10:38"), ("2146", "21:46"), ("938", "09:38"), ("9:38 pm", "09:38"),
                                          ("2460", None), ("25:00", None), ("12", None), (None, None)])
def test_norm_time(raw, expected):
    assert norm_time(raw) == expected


@pytest.mark.parametrize("raw,expected", [("$1,234.50", 1234.5), ("13", 13), (13.0, 13), ("abc", None), (None, None),
                                          (True, None)])
def test_num(raw, expected):
    assert num(raw) == expected


def test_resolve_date_uses_previous_year_when_far_future():
    assert resolve_date(10, 16, TODAY) == "10/16/2026"
    assert resolve_date(10, 24, TODAY) == "10/24/2026"  # within 7 days ahead
    assert resolve_date(12, 30, TODAY) == "12/30/2025"
    assert resolve_date(2, 30, TODAY) is None
    assert resolve_date(None, 3, TODAY) is None


def test_hours_cross_midnight():  # acceptance 4
    assert hours_between("18:00", "01:30") == 7.5
    assert hours_between("11:00", "21:46") == 10.77
    assert hours_between(None, "21:46") is None


# ---- calculations / acceptance -----------------------------------------------------

def test_worked_example_record_and_row():  # acceptance 1 (§8)
    rec = build_record(SAMPLE_RAW, TODAY)
    assert rec == {
        "date": "10/16/2026", "departure_time": "10:38", "departure_mileage": 52, "online_time": "11:00",
        "offline_time": "21:46", "arrival_time": "22:09", "arrival_mileage": 303, "batches": None, "orders": 13,
        "earnings": 187.82, "online_hours": 10.77, "onclock_hours": 11.52, "gas_at": "32", "gas_after": "540",
        "miles_driven": 257, "active_hours": None, "gas_before_shift": None, "gas_after_shift": None,
        "weekday": None, "fuel": [],
    }
    assert build_row(rec) == ["10/16/2026", "10:38", 52, "11:00", "21:46", "22:09", 303, "", 13, 187.82, 10.77,
                              11.52, "32", "540", 257, None, "", None, None]


def test_no_gas_stop():  # acceptance 2
    rec = build_record({**SAMPLE_RAW, "departure_mileage": 303, "arrival_mileage": 52, "gas_fills": []}, TODAY)
    assert rec["miles_driven"] == 303 - 52
    assert rec["gas_at"] is None and rec["gas_after"] is None
    row = build_row(rec)
    assert row[12] == "" and row[13] == ""


def test_two_gas_stops():  # acceptance 3
    raw = {**SAMPLE_RAW, "departure_mileage": 100, "arrival_mileage": 200,
           "gas_fills": [{"at": 32, "after": 540}, {"at": "40", "after": "$520"}]}
    rec = build_record(raw, TODAY)
    # (100-32) + (540-40) + (520-200) = 68 + 500 + 320
    assert rec["miles_driven"] == 888
    assert rec["gas_at"] == "32, 40" and rec["gas_after"] == "540, 520"
    assert miles_driven(None, 200, []) is None


def test_missing_fields_listed_but_gas_optional():  # acceptance 5
    rec = build_record({**SAMPLE_RAW, "arrival_mileage": 20, "gas_fills": None, "orders": None}, TODAY)
    assert missing_fields(rec) == ["Batch count", "Order count"]


def test_gas_fills_tolerates_junk():
    rec = build_record({**SAMPLE_RAW, "gas_fills": [{"at": 32}, "nonsense", {"at": 10, "after": 300}]}, TODAY)
    assert rec["gas_at"] == "10"


# ---- header validation ------------------------------------------------------------

def test_headers_ok():
    assert header_problems(HEADERS) == []
    assert header_problems(["anything"] + [f"  {h}  " for h in HEADERS[1:]]) == []  # A1 unchecked, trim


def test_headers_missing_and_swapped():  # acceptance 6
    only_b_to_l = HEADERS[:12]
    assert header_problems(only_b_to_l) == [
        "M1 should be “Gas At Mileage” but is “”",
        "N1 should be “Post-Gas Mileage” but is “”",
        "O1 should be “Miles Driven” but is “”",
        "P1 should be “Active Hours” but is “”",
        "Q1 should be “Session” but is “”",
        "R1 should be “Gas Before Shift” but is “”",
        "S1 should be “Gas After Shift” but is “”",
    ]
    swapped = HEADERS.copy()
    swapped[1], swapped[2] = swapped[2], swapped[1]
    assert [p[:2] for p in header_problems(swapped)] == ["B1", "C1"]


class FakeBackend:
    """An in-memory tab: ``values`` is what the sheet holds (row 1 = headers)."""

    def __init__(self, headers, *rows):
        self.values = [list(headers), *[list(r) for r in rows]]
        self.writes, self.backups = [], []

    def rows(self):
        values = [list(r) for r in self.values]
        while values and all(str(v).strip() == "" for v in values[-1]):
            values.pop()  # the API leaves off trailing empty rows
        return values

    def write(self, first_row, rows):
        self.writes.append((first_row, len(rows)))
        while len(self.values) < first_row - 1 + len(rows):
            self.values.append([])
        for i, row in enumerate(rows):  # None leaves a cell as it is, as the Sheets API does
            old = self.values[first_row - 1 + i]
            self.values[first_row - 1 + i] = [old[j] if v is None and j < len(old) else ("" if v is None else v)
                                              for j, v in enumerate(row)]

    def backup(self, title):
        self.backups.append(title)

    def replace_tab(self, title, rows, marks, note):
        self.tabs = getattr(self, "tabs", {})
        self.tabs[title] = (rows, marks)


ROW = build_row(build_record(SAMPLE_RAW, TODAY))


def test_save_writes_nothing_when_headers_wrong():  # acceptance 6
    backend = FakeBackend(HEADERS[:12])
    with pytest.raises(StepError, match="M1 should be"):
        sheets.save_record(build_record(SAMPLE_RAW, TODAY), backend)
    assert backend.writes == []


def test_save_writes_below_the_last_filled_row():
    backend = FakeBackend(HEADERS, ["10/15/2026", "11:13"], [], ["10/14/2026"])
    msg = sheets.save_record(build_record(SAMPLE_RAW, TODAY), backend)
    assert msg == "Saved row for 10/16/2026 (row 5)" and backend.writes == [(5, 1)]
    assert backend.values[4][14] == 257
    assert sheets.save_record(build_record(SAMPLE_RAW, TODAY), FakeBackend(HEADERS)).endswith("(row 2)")


def test_save_same_date_same_values_writes_nothing():
    sheet_row = ["2026-10-16"] + [str(v) for v in ROW[1:]]  # typed by hand, shown as text
    sheet_row[12] = "32"
    backend = FakeBackend(HEADERS, sheet_row)
    assert sheets.save_record(build_record(SAMPLE_RAW, TODAY), backend) == "Already in the sheet (row 2); nothing changed"
    assert backend.writes == []


def test_save_same_date_different_values_asks_then_replaces():
    from taskdeck.core import NeedsConfirmation

    old = list(ROW)
    old[9] = 190
    backend = FakeBackend(HEADERS, ["10/15/2026"], old)
    with pytest.raises(NeedsConfirmation) as info:
        sheets.save_record(build_record(SAMPLE_RAW, TODAY), backend)
    assert "Row 3 already has 10/16/2026" in str(info.value) and "Earnings: 190 → 187.82" in str(info.value)
    assert info.value.confirm_label == "Replace row 3" and backend.writes == []
    assert sheets.save_record(info.value.payload, backend) == "Replaced row 3 (10/16/2026)"
    assert backend.writes == [(3, 1)] and backend.values[2][9] == 187.82


def test_replace_refuses_if_the_row_moved():
    backend = FakeBackend(HEADERS, ["10/15/2026"])
    with pytest.raises(StepError, match="changed since"):
        sheets.save_record({**build_record(SAMPLE_RAW, TODAY), "_replace_row": 2}, backend)


def test_save_refuses_when_date_already_twice():
    backend = FakeBackend(HEADERS, ROW, ROW)
    with pytest.raises(StepError, match="Reconcile"):
        sheets.save_record(build_record(SAMPLE_RAW, TODAY), backend)
    assert backend.writes == []


# ---- reconciliation -------------------------------------------------------------------

from taskdeck.jobs.daily_log import reconcile, reconcile_job  # noqa: E402

def pad(cells):
    return list(cells) + [""] * (19 - len(cells))


DAY15 = ["10/15/2026", "11:13", 191, "11:29", "21:01", "21:28", 53, 6, 10, 115.34, 9.53, 10.25, "-", "-", 138]
MESSY = [HEADERS, DAY15] + [[]] * 39 + [["2026-10-18", "8:37", 303, "8:54"], DAY15[:12] + ["", "", 138], ROW]


def test_plan_for_the_messy_sheet():
    plan = reconcile.plan(MESSY)
    assert plan.changes == [
        "Remove 39 blank rows (rows 3–41).",
        "Remove row 43: a duplicate of row 2 (10/15/2026).",
        "Row 42: write the date “2026-10-18” as 10/18/2026.",
        "Put the rows in date order.",
    ]
    assert [r[0] for r in plan.rows] == ["10/15/2026", "10/16/2026", "10/18/2026"]
    assert plan.rows[0] == pad(DAY15)  # the hand-typed copy is kept
    assert plan.span == 44
    assert plan.remarks == [
        "Row 42 (10/18) Missing: Offline, Arr time, Arr mi, Batches, +2 more",
        "Row 44 (10/16) Missing: Batches",
    ]


def test_plan_keeps_the_more_complete_of_two_different_rows():
    partial = DAY15[:5]
    plan = reconcile.plan([HEADERS, partial, DAY15[:4] + ["21:05"] + DAY15[5:]])
    assert len(plan.rows) == 1 and plan.rows[0][4] == "21:05"
    assert "Remove row 2: another row for 10/15/2026" in plan.changes[0]


def test_plan_tidy_sheet_has_no_changes():
    plan = reconcile.plan([HEADERS, DAY15, ROW])
    assert not plan.changed and plan.rows == [pad(DAY15), ROW]


def test_plan_keeps_rows_without_a_date_at_the_end():
    plan = reconcile.plan([HEADERS, ["note"], [], ROW, DAY15])
    assert [r[0] for r in plan.rows] == ["10/15/2026", "10/16/2026", "note"]
    assert any("no readable date" in r for r in plan.remarks)


def test_reconcile_job_previews_then_applies_with_backup(monkeypatch):
    backend = FakeBackend(*MESSY)
    monkeypatch.setattr(sheets, "make_backend", lambda s, timeout=30: backend)
    report = reconcile_job.PLUGIN.run({}, settings=SETTINGS)
    assert report.ok, report.error
    assert report.result.title == "4 fixes to apply" and backend.writes == []  # preview writes nothing
    ok, msg = reconcile_job.PLUGIN.try_commit(report.result.payload, SETTINGS)
    assert ok, msg
    assert len(backend.backups) == 1 and backend.backups[0] in msg
    assert backend.rows() == [HEADERS, pad(DAY15), pad(ROW[:15]), pad(["10/18/2026", "8:37", 303, "8:54"])]
    assert "Estimated" in backend.tabs and "Estimated tab updated" in msg
    again = reconcile_job.PLUGIN.run({}, settings=SETTINGS).result
    assert again.title == "The Database tab is tidy" and again.payload["rows"] is None  # only the Estimated tab
    backend.backups.clear()
    ok, msg = reconcile_job.PLUGIN.try_commit(again.payload, SETTINGS)
    assert ok and backend.backups == [] and msg == "Estimated tab updated"


def test_reconcile_refuses_if_the_sheet_changed(monkeypatch):
    backend = FakeBackend(*MESSY)
    monkeypatch.setattr(sheets, "make_backend", lambda s, timeout=30: backend)
    payload = reconcile_job.PLUGIN.run({}, settings=SETTINGS).result.payload
    backend.values.append(["10/20/2026"])
    ok, msg = reconcile_job.PLUGIN.try_commit(payload, SETTINGS)
    assert not ok and "changed since" in msg and backend.backups == []


# ---- model endpoints ----------------------------------------------------------------

def test_endpoints_from_settings():
    eps = extract.endpoints({"llm_url": "http://ws:8080/v1/chat/completions", "fallback_api_key": "k"})
    assert [e.label for e in eps] == ["AI Workstation", "Gemini", "Gemini (flash-lite)"]
    assert eps[2].model == "gemini-flash-lite-latest"
    assert eps[1].model == "gemini-flash-latest" and "generativelanguage.googleapis.com" in eps[1].url
    assert [e.label for e in extract.endpoints({"llm_url": "x"})] == ["AI Workstation"]  # no key -> no fallback


# ---- whole job through the plugin contract ------------------------------------------------

SETTINGS = {"llm_url": "http://ws:8080/v1/chat/completions", "service_account_json": "{}"}


def test_parse_is_side_effect_free_and_previews(monkeypatch):
    monkeypatch.setattr(extract, "ask_model", lambda text, settings, **kw: (dict(SAMPLE_RAW), "Gemini"))
    monkeypatch.setattr(daily_log, "build_records", lambda raw: build_records(raw, TODAY))
    monkeypatch.setattr(sheets, "make_backend", lambda s: pytest.fail("parse must not touch the sheet"))
    report = daily_log.PLUGIN.run({"log": SAMPLE_LOG}, settings=SETTINGS)
    assert report.ok, report.error
    rows = dict(report.result.rows)
    assert rows["Earnings"] == "$187.82" and rows["Batch count"] == "—" and rows["Miles driven"] == "257"
    assert report.result.warning == "Not found: Batch count."
    assert report.result.payload["earnings"] == 187.82  # sheet gets the plain number
    assert report.result.title == "Row for 10/16/2026 · parsed by Gemini"


def test_parse_requires_model_url():
    report = daily_log.PLUGIN.run({"log": SAMPLE_LOG}, settings={})
    assert not report.ok and "AI Workstation URL or a Gemini API key" in report.error


def test_parse_requires_log_text():
    assert "required" in daily_log.PLUGIN.run({"log": "  "}, settings=SETTINGS).error


def test_commit_validates_then_appends(monkeypatch):
    backend = FakeBackend(HEADERS)
    monkeypatch.setattr(sheets, "make_backend", lambda s: backend)
    ok, msg = daily_log.PLUGIN.try_commit(build_record(SAMPLE_RAW, TODAY), SETTINGS)
    assert ok and msg == "Saved row for 10/16/2026 (row 2)"
    assert backend.writes == [(2, 1)]


def test_commit_without_key_explains():
    ok, msg = daily_log.PLUGIN.try_commit(build_record(SAMPLE_RAW, TODAY), {"llm_url": "x"})
    assert not ok and "service account key" in msg


def test_commit_with_bad_key_explains():
    ok, msg = daily_log.PLUGIN.try_commit(build_record(SAMPLE_RAW, TODAY), {"service_account_json": '{"type": "user"}'})
    assert not ok and "isn't a service account key" in msg


def test_settings_test_button_lists_each_model(monkeypatch):
    monkeypatch.setattr(extract, "ping", lambda e: f"✓ {e.label}: answered in 1.0 s")
    assert extract.test_models({"llm_url": "http://ws:8080/v1/chat/completions"}).splitlines() == [
        "✓ AI Workstation: answered in 1.0 s", "Gemini: not set up (no API key)"]
    assert daily_log.PLUGIN.settings_actions[0].label == "Test AI models"


# ---- readiness (checked when the job opens) ---------------------------------------------

import json as _json

GOOD_KEY = _json.dumps({"type": "service_account", "client_email": "bot@p.iam.gserviceaccount.com",
                        "private_key": "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"})
READY = {"fallback_api_key": "k", "sheet_id": "S", "service_account_json": GOOD_KEY}


def messages(problems, blocking=True):
    return [p.message for p in problems if p.blocking == blocking]


def test_ready_needs_model_key_and_sheet(monkeypatch):
    monkeypatch.setattr("taskdeck.shared.google.ServiceAccountKey.check", lambda self: None)
    assert daily_log.PLUGIN.check_ready(READY) == []
    got = messages(daily_log.PLUGIN.check_ready({}))
    assert any("Sheet ID" in m for m in got)
    assert any("service account key" in m for m in got)
    assert any("AI Workstation URL or a Gemini API key" in m for m in got)


def test_ready_reports_unreadable_key():
    got = messages(daily_log.PLUGIN.check_ready({**READY, "service_account_json": GOOD_KEY[:50]}))
    assert any("isn't valid JSON" in m for m in got)
    got = messages(daily_log.PLUGIN.check_ready(READY))  # parses, but the private key is junk
    assert any("damaged or incomplete" in m for m in got)


def test_ready_flags_localhost_workstation():
    p = daily_log.PLUGIN.check_ready({**READY, "llm_url": "http://localhost:8080/v1/chat/completions"})
    assert any("phone itself" in m for m in messages(p, blocking=False))  # Gemini key set: only a warning


def test_ready_online_checks_sheet_headers(monkeypatch):
    monkeypatch.setattr(sheets, "make_backend", lambda s, timeout=30: FakeBackend(HEADERS[:12]))
    p = daily_log.PLUGIN.check_ready_online(READY)
    assert any("M1 should be" in m for m in messages(p))
    monkeypatch.setattr(sheets, "make_backend", lambda s, timeout=30: FakeBackend(HEADERS))
    assert daily_log.PLUGIN.check_ready_online(READY) == []
    monkeypatch.setattr(sheets, "make_backend", lambda s, timeout=30: FakeBackend(*MESSY))
    (p,) = daily_log.PLUGIN.check_ready_online(READY)
    assert not p.blocking and p.fix == "job:daily_log_reconcile" and "39 blank rows" in p.message


def test_ready_online_no_connection_is_not_blocking(monkeypatch):
    def offline(s, timeout=30):
        raise StepError("Can't reach sheets.googleapis.com: Network is unreachable")

    monkeypatch.setattr(sheets, "make_backend", offline)
    p = daily_log.PLUGIN.check_ready_online(READY)
    assert p and not p[0].blocking and "no connection" in p[0].message


class FakeClient:
    def __init__(self, values):
        self.values, self.writes = values, []

    def get_values(self, rng, raw=False):
        return self.values

    def write_rows(self, rng, rows):
        self.writes.append((rng, rows))


def test_service_account_backend_writes_exact_range():
    backend = sheets.ServiceAccountBackend.__new__(sheets.ServiceAccountBackend)
    backend.client, backend.tab = FakeClient([HEADERS]), "Sheet1"
    assert backend.rows() == [HEADERS]
    backend.write(5, [ROW, ["x"]])
    assert backend.client.writes == [("'Sheet1'!A5:S6", [ROW, ["x"] + [""] * 18])]
    assert ROW[15] is None  # sent as null: the API leaves Active Hours as it is


def test_workstation_api_key_is_sent():
    (ws,) = extract.endpoints({"llm_url": "http://100.83.88.59:8080/v1/chat/completions", "llm_api_key": "secret"})
    assert ws.api_key == "secret" and ws.label == "AI Workstation"


def test_plan_accepts_dates_without_leading_zeros():
    day3 = ["10/3/2026"] + DAY15[1:]
    plan = reconcile.plan([HEADERS, day3, DAY15])
    assert not plan.changed  # the sheet's own date format, not a problem
    assert reconcile.plan([HEADERS, ["2026-10-03"] + DAY15[1:]]).changes == [
        "Row 2: write the date “2026-10-03” as 10/3/2026."]


def row(**cells):
    """A sheet row from record fields, everything else empty."""
    out = [""] * 19
    for c in COLUMNS:
        if c.field in cells:
            out[c.number - 1] = cells[c.field]
    return out


FULL = dict(date="10/16/2026", departure_time="10:38", departure_mileage=52, online_time="11:00",
            offline_time="21:46", arrival_time="22:09", arrival_mileage=303, batches=6, orders=13, earnings=187.82)


def test_dash_means_known_missing_and_flows_into_calculated_columns():  # case 1
    plan = reconcile.plan([HEADERS, row(**{**FULL, "offline_time": "-", "arrival_time": "-"}, miles_driven=251)])
    assert plan.changes == ["Row 2 (10/16/2026): Online Hours → - (an input is “-”); "
                            "Onclock Hours → - (an input is “-”)."]
    assert plan.remarks == []  # "-" is fine
    assert plan.rows[0][10] == "-" and plan.rows[0][11] == "-"


def test_empty_input_is_reported_not_its_calculated_column():  # case 2
    plan = reconcile.plan([HEADERS, row(**{**FULL, "offline_time": ""}, onclock_hours=11.52, miles_driven=251)])
    assert plan.changes == [] and plan.remarks == ["Row 2 (10/16) Missing: Offline"]


def test_calculated_columns_are_filled_when_inputs_are_there():  # case 3
    plan = reconcile.plan([HEADERS, row(**FULL, gas_at="32", gas_after="540")])
    assert plan.changes == ["Row 2 (10/16/2026): Online Hours → 10.77 (calculated); "
                            "Onclock Hours → 11.52 (calculated); Miles Driven → 257 (calculated)."]
    assert plan.rows[0][10:15] == [10.77, 11.52, "32", "540", 257]


def test_existing_calculated_values_and_dashes_are_left_alone():
    done = row(**FULL, online_hours="-", onclock_hours=11.52, miles_driven=251)
    plan = reconcile.plan([HEADERS, done])
    assert not plan.changed and plan.remarks == [] and plan.rows[0] == done


def test_gas_columns():
    half = reconcile.plan([HEADERS, row(**FULL, gas_at="32", online_hours=1, onclock_hours=1)])
    assert half.remarks == ["Row 2 (10/16) Missing: Gas after"] and not half.changed
    dash = reconcile.plan([HEADERS, row(**FULL, gas_at="-", gas_after="-", online_hours=1, onclock_hours=1)])
    assert dash.changes == ["Row 2 (10/16/2026): Miles Driven → - (an input is “-”)."] and dash.remarks == []
    odd = reconcile.plan([HEADERS, row(**FULL, gas_at="32, 40", gas_after="540", online_hours=1, onclock_hours=1)])
    assert odd.remarks == ["Row 2 (10/16) Missing: a matching gas stop"] and not odd.changed


def test_day_off_row():
    plan = reconcile.plan([HEADERS, row(date="9/7/2026", departure_time="-", earnings="-")])
    assert plan.changes == ["Row 2 (9/7/2026): Onclock Hours → - (an input is “-”)."]
    assert plan.remarks == ["Row 2 (9/7) Missing: Dep mi, Online, Offline, Arr time, +3 more"]


def test_missing_line_fits_two_phone_lines():
    import textwrap
    from datetime import date

    names = ["Dep time", "Dep mi", "Online", "Offline", "Arr time", "Arr mi", "Batches", "Orders", "Earnings"]
    line = reconcile.missing_line(123, date(2026, 12, 31), names)
    assert len(textwrap.wrap("• " + line, reconcile.LINE_CHARS)) <= 2 and line.endswith("more")
    assert line.startswith("Row 123 (12/31) Missing: Dep time, ")  # column order kept
    assert reconcile.missing_line(2, date(2026, 9, 10), ["Online", "Arr time"]) == "Row 2 (9/10) Missing: Online, Arr time"


# ---- day off: "12/3 off" is a row of hyphens, no model involved --------------------------------------

def test_day_off_rule():
    from datetime import date

    from taskdeck.jobs.daily_log.record import COLUMNS, day_off_record

    today = date(2026, 12, 5)
    for text in ("12/3 Off", "12/3/2026 OFF", "Dec 3 off", "Wednesday, December 3rd - off", "12-3 Off."):
        record = day_off_record(text, today)
        assert record and record["date"] == "12/03/2026", text
        off_shift = ("gas_before_shift", "gas_after_shift")  # left as they are: gas may be typed in by hand
        assert all(record[c.field] == "-" for c in COLUMNS if c.field not in ("date", "session") + off_shift)
        assert record["session"] is None and all(record[f] is None for f in off_shift)
    for text in ("12/3 off\nOnline at 10:00", "12/3", "off", "12/3 offline at 9", "Friday October 16th\n13 orders",
                 "12/3 day off", "12/3 didn't work"):  # just "Off"
        assert day_off_record(text, today) is None, text


def test_day_off_needs_no_model():
    from taskdeck.jobs.daily_log import PLUGIN

    report = PLUGIN.run({"log": "12/3 off"}, settings={})  # no AI Workstation, no Gemini key
    assert report.ok, report.error
    assert "day-off rule" in report.result.title
    assert dict(report.result.rows)["Earnings"] == "-"


# ---- a busy model doesn't hold up the next one -----------------------------------------------------------

def test_busy_model_moves_on_to_the_next_at_once(monkeypatch):
    from taskdeck.shared import llm
    from taskdeck.shared.http import HttpError

    slept, asked = [], []
    monkeypatch.setattr(llm.time, "sleep", slept.append)
    monkeypatch.setattr(llm, "reachable", lambda url, timeout: True)

    def post_json(url, payload, headers=None, timeout=0):
        asked.append(payload["model"])
        if payload["model"] == "busy":
            raise HttpError("HTTP 503: high demand", 503, '{"error": {"message": "high demand"}}')
        return {"choices": [{"message": {"content": '{"ok": true}'}}]}
    monkeypatch.setattr(llm, "post_json", post_json)
    first = llm.ModelEndpoint("Gemini", "https://g", "busy", "k")
    second = llm.ModelEndpoint("Gemini (lite)", "https://g", "lite", "k")
    answer, used = llm.chat_json_with_fallback([first, second], "sys", "user")
    assert used is second and asked == ["busy", "lite"] and slept == []  # no retry pauses on the busy one

    asked.clear()
    with pytest.raises(StepError):
        llm.chat_json_with_fallback([first], "sys", "user")  # the last model still retries
    assert asked == ["busy"] * 3 and slept == [2.0, 5.0]


def test_gemini_models_with_a_fallback_get_less_time():
    from taskdeck.jobs.daily_log import extract

    eps = extract.endpoints({"fallback_api_key": "k", "fallback_model": "gemini-flash-latest"})
    assert [(e.model, e.timeout) for e in eps[1:]] == [("gemini-flash-latest", extract.BUSY_GEMINI_TIMEOUT),
                                                       ("gemini-flash-lite-latest", 30)]


def test_day_off_row_saves_as_hyphens():
    from taskdeck.jobs.daily_log.record import day_off_record
    from taskdeck.jobs.daily_log import reconcile

    backend = FakeBackend(HEADERS)
    assert sheets.save_record(day_off_record("12/3 off", date(2026, 12, 5)), backend).endswith("(row 2)")
    row = backend.values[1]
    assert row[0] in ("12/3/2026", "12/03/2026") and set(row[1:15]) == {"-"} and row[16] == ""
    assert not reconcile.plan(backend.rows()).changed  # the sheet check is happy with it


# ---- several days in one paste ----------------------------------------------------------------------------

MULTI = "Friday October 16th\nStart time 10:38\n\n13 orders for $187.82\n\n12/3 Off\n\nWed Dec 4\nOnline at 0945"


def test_split_logs_on_a_blank_line_before_a_date():
    from taskdeck.jobs.daily_log.record import split_logs

    assert split_logs(MULTI) == ["Friday October 16th\nStart time 10:38\n\n13 orders for $187.82", "12/3 Off",
                                 "Wed Dec 4\nOnline at 0945"]  # the blank line inside the first log stays
    assert split_logs("Friday October 16th\n13 orders\n") == ["Friday October 16th\n13 orders"]


def test_several_days_parse_and_save_in_order(monkeypatch):
    from taskdeck.jobs.daily_log import PLUGIN

    asked = []

    def ask_model(log, settings, **kw):
        asked.append(log.splitlines()[0])
        month, day = (10, 16) if "October" in log else (12, 4)
        return {**SAMPLE_RAW, "month": month, "day": day}, "AI Workstation"
    monkeypatch.setattr(extract, "ask_model", ask_model)
    report = PLUGIN.run({"log": MULTI}, settings={"llm_url": "http://ws:8080/v1"})
    assert report.ok, report.error
    assert asked == ["Friday October 16th", "Wed Dec 4"]  # the day off needs no model
    records = report.result.payload
    assert [r["date"][:5] for r in records] == ["10/16", "12/03", "12/04"]
    assert report.result.title == "3 rows, saved in this order"
    assert report.result.rows[0][0].startswith("— Row 1: 10/16")

    backend = FakeBackend(HEADERS)
    monkeypatch.setattr(sheets, "make_backend", lambda settings: backend)
    message = PLUGIN.commit(records, {})
    assert message.count("Saved row") == 3 and len(backend.rows()) == 4  # headers + the 3 days, in order
    assert message.index("10/16") < message.index("12/03") < message.index("12/04")


def test_several_days_stop_at_a_row_that_needs_an_ok(monkeypatch):
    from taskdeck.core import NeedsConfirmation
    from taskdeck.jobs.daily_log import PLUGIN
    from taskdeck.jobs.daily_log.record import day_off_record

    # The same day's values on 10/17 don't fit after 10/16 (the sanity checks would ask): not what this tests.
    first = {**build_record({**SAMPLE_RAW, "month": 10, "day": 16}, TODAY), "_checked": True}
    second = {**first, "date": "10/17/2026"}
    third = day_off_record("10/18 Off", TODAY)
    backend = FakeBackend(HEADERS)
    monkeypatch.setattr(sheets, "make_backend", lambda settings: backend)
    sheets.save_record({**second, "earnings": 1.0}, backend)  # 10/17 is already there, different
    with pytest.raises(NeedsConfirmation) as ask:
        PLUGIN.commit([first, second, third], {})
    assert str(ask.value).startswith("Saved so far: Saved row for 10/16")
    assert ask.value.confirm_label.endswith("and save the rest")
    message = PLUGIN.commit(ask.value.payload, {})  # the button: replace 10/17, then the rest
    assert message.startswith("Replaced row 2") and "10/18" in message
    assert len(backend.rows()) == 4  # headers + 3 days, no duplicates


# ---- the Estimated tab ---------------------------------------------------------------

from taskdeck.jobs.daily_log import estimate  # noqa: E402


def worked_day(d, dep, on, off, arr, **cells):
    return row(date=d, departure_time=dep, online_time=on, offline_time=off, arrival_time=arr, earnings=100, **cells)


TYPICAL = [worked_day(f"11/{d}/2026", "9:00", f"9:{15 + d % 5}", "20:00", f"20:{25 + d % 5}") for d in range(1, 8)]


def test_typical_gaps_come_from_recorded_pairs_only():
    how = estimate.typical(TYPICAL + [worked_day("11/9/2026", "9:00", "", "20:00", "-"),
                                      worked_day("11/10/2026", "9:00", "17:00", "20:00", "")])  # 8 h: a typo
    assert how.gaps[("departure_time", "online_time")] == (17, 7)
    assert how.gaps[("offline_time", "arrival_time")] == (27, 7)
    assert estimate.typical(TYPICAL[:4]).gaps == {}  # too few days to say


def test_estimates_fill_times_and_their_calculated_columns():
    rows = TYPICAL + [worked_day("12/1/2026", "8:39", "", "21:00", "-")]
    sheet = estimate.build(HEADERS, rows)
    last = sheet.rows[-1]
    assert last[3] == "8:56" and last[5] == "21:27"  # online = departure + 17, arrival = offline + 27
    assert last[10] == 12.07 and last[11] == 12.8  # online and on-clock hours from them
    assert last[-1] == "Online, Arr time, Online hrs, Onclock hrs"
    assert {(len(sheet.rows) - 1, c) for c in (3, 5, 10, 11)} <= set(sheet.marks)
    assert sheet.rows[0][-1] == "Estimated"
    assert rows[-1][3] == ""  # the Database row itself is untouched


def test_recorded_hours_beat_the_typical_gap():
    sheet = estimate.build(HEADERS, TYPICAL + [worked_day("12/2/2026", "8:00", "", "20:00", "", online_hours=10.5)])
    assert sheet.rows[-1][3] == "9:30"


def test_days_off_and_counts_are_never_estimated():
    off = row(**{c.field: "-" for c in COLUMNS if c.field != "date"}, date="12/3/2026")
    sheet = estimate.build(HEADERS, TYPICAL + [off])
    assert sheet.rows[-1][:-1] == off and sheet.rows[-1][-1] == ""


def test_active_hours_is_copied_and_checked():
    headers = HEADERS
    day = worked_day("9/18/2026", "16:09", "16:19", "21:06", "", online_hours=4.78)
    day[15] = 4.78
    assert estimate.build(headers, [day]).rows[1][15] == 4.78
    (remark,) = estimate.suspect_active_hours(headers, [day])
    assert "Row 2" in remark and "same as Online Hours" in remark


def test_impossible_miles_are_flagged():
    reading, miles = estimate.suspect_miles([row(date="11/12/2026", departure_mileage=4002, arrival_mileage=259,
                                                 miles_driven=3743)])
    assert "Dep mi 4002" in reading and "3743" in miles and "4002 → 259" in miles


def test_a_missed_gas_stop_is_flagged_then_estimated():
    day = worked_day("11/4/2026", "16:25", "16:46", "21:37", "22:27", departure_mileage=92, arrival_mileage=470,
                     onclock_hours=6.03)
    (remark,) = estimate.suspect_miles([day])
    assert "no gas stop" in remark
    day[12:15] = ["-", "-", "-"]  # gas stop not known: no longer flagged...
    assert estimate.suspect_miles([day]) == []
    history = [worked_day(f"10/{d}/2026", "9:00", "9:19", "17:00", "17:25", departure_mileage=300,
                          arrival_mileage=200 + d, gas_at=150, gas_after=580 + d % 3, onclock_hours=8,
                          miles_driven=124) for d in range(1, 8)]  # 15.5 miles per on-clock hour
    est = estimate.build(HEADERS, history + [day]).rows[-1]  # ...and estimated
    assert est[12:15] == [92, 581, 111] and "Gas at, Gas after, Miles" in est[-1]


def test_negative_miles_are_not_calculated_and_warned_about():
    record = build_record({**SAMPLE_RAW, "departure_mileage": 92, "arrival_mileage": 470, "gas_fills": []}, TODAY)
    assert record["miles_driven"] is None
    assert "no gas stop" in " ".join(mileage_warnings(record))
    record = build_record({**SAMPLE_RAW, "departure_mileage": 4002}, TODAY)
    assert "4002" in " ".join(mileage_warnings(record))


def test_old_tab_name_means_the_database_tab():
    assert sheets.tab_name({"sheet_tab": "Sheet1"}) == sheets.tab_name({}) == "Database"


# ---- a split day: two sessions ----------------------------------------------------------------------------

SPLIT_LOG = """Sunday December 13th
Start time 0846
Starting mileage $395 MI
Online at 9:09
Offline at 1614
Offline mileage 312 mi
Back online at 1852
Back online mileage 266 MI
Offline at 2223
11 orders for $127.19
Six batches for 8 hours and 24 minutes
Arrival time 2252
Ending mileage 183 mi"""
SPLIT_RAW = {
    "month": 12, "day": 13, "departure_time": "0846", "departure_mileage": 395, "online_time": "9:09",
    "offline_time": "2223", "arrival_time": "2252", "arrival_mileage": 183, "batches": 6, "orders": 11,
    "earnings": 127.19, "active_minutes": 504, "gas_fills": [],
    "breaks": [{"offline_time": "1614", "offline_mileage": 312, "online_time": "1852", "online_mileage": 266}],
}
SPLIT_TODAY = date(2026, 12, 18)


def test_a_split_day_is_one_row_per_session_without_the_break():
    one, two = build_records(SPLIT_RAW, SPLIT_TODAY)
    assert one == {
        "date": "12/13/2026", "departure_time": "08:46", "departure_mileage": 395, "online_time": "09:09",
        "offline_time": "16:14", "arrival_time": "-", "arrival_mileage": 312, "batches": "-", "orders": "-",
        "earnings": "-", "online_hours": 7.08, "onclock_hours": 7.47, "gas_at": None, "gas_after": None,
        "miles_driven": 83, "active_hours": "-", "session": 1, "gas_before_shift": None, "gas_after_shift": None,
        "weekday": None, "fuel": [],
    }
    assert two == {
        "date": "12/13/2026", "departure_time": "-", "departure_mileage": 266, "online_time": "18:52",
        "offline_time": "22:23", "arrival_time": "22:52", "arrival_mileage": 183, "batches": 6, "orders": 11,
        "earnings": 127.19, "online_hours": 3.52, "onclock_hours": 4.0, "gas_at": None, "gas_after": None,
        "miles_driven": 83, "active_hours": "8:24", "session": 2, "gas_before_shift": None, "gas_after_shift": None,
        "weekday": None, "fuel": [],
    }
    assert missing_fields(one) == missing_fields(two) == []
    assert build_records({**SPLIT_RAW, "breaks": []}, SPLIT_TODAY)[0].get("session") is None


def test_split_day_gas_stops_go_to_their_session():
    raw = {**SPLIT_RAW, "gas_fills": [{"at": 300, "after": 590, "session": 2}]}
    one, two = build_records({**raw, "breaks": [{**raw["breaks"][0], "online_mileage": 300}]}, SPLIT_TODAY)
    assert one["gas_at"] is None and two["gas_at"] == "300" and two["miles_driven"] == 407


def test_a_split_day_parses_and_saves_two_rows(monkeypatch):
    monkeypatch.setattr(extract, "ask_model", lambda text, settings, **kw: (dict(SPLIT_RAW), "Gemini"))
    monkeypatch.setattr(daily_log, "build_records", lambda raw: build_records(raw, SPLIT_TODAY))
    report = daily_log.PLUGIN.run({"log": SPLIT_LOG}, settings=SETTINGS)
    assert report.ok, report.error
    assert report.result.title == "2 rows, saved in this order"
    assert report.result.rows[0][0] == "— Row 1: 12/13/2026 session 1 —"
    backend = FakeBackend(HEADERS, ROW)
    backend.values[1][15] = "11:00"  # Active Hours typed in by hand
    monkeypatch.setattr(sheets, "make_backend", lambda settings: backend)
    message = daily_log.PLUGIN.commit(report.result.payload, {})
    assert message == ("Saved row for 12/13/2026 session 1 (row 3); Saved row for 12/13/2026 session 2 (row 4)")
    assert [r[16] for r in backend.values[2:]] == [1, 2] and backend.values[1][15] == "11:00"
    # Saving it again changes nothing; the sheet check is happy with two rows for the day.
    assert daily_log.PLUGIN.commit(report.result.payload, {}).count("nothing changed") == 2
    assert not reconcile.plan(backend.rows()).changed


def test_active_hours_comes_from_the_batches_line():
    from taskdeck.jobs.daily_log.record import active_hours

    assert [active_hours(v) for v in (504, "504", 58, 600, 0, None, "x", 7.5)] == [
        "8:24", "8:24", "0:58", "10:00", None, None, None, None]
    rec = build_record({**SAMPLE_RAW, "active_minutes": 638}, TODAY)
    assert rec["active_hours"] == "10:38" and build_row(rec)[15] == "10:38"
    assert "active_minutes" in extract.PROMPT and "batches for" in extract.PROMPT


def test_a_saved_active_hours_replaces_an_empty_cell_after_asking():
    one, two = build_records(SPLIT_RAW, SPLIT_TODAY)
    saved = ["" if v is None else v for v in build_row({**two, "active_hours": None})]  # as the sheet holds it
    backend = FakeBackend(HEADERS, build_row(one), saved)
    assert sheets.save_record(one, backend).startswith("Already in the sheet")
    with pytest.raises(NeedsConfirmation, match="Active Hours: \\(empty\\) → 8:24") as info:
        sheets.save_record(two, backend)
    sheets.save_record(info.value.payload, backend)
    assert backend.values[2][15] == "8:24" and not reconcile.plan(backend.rows()).changed


def test_saving_a_row_leaves_active_hours_alone():
    backend = FakeBackend(HEADERS, ROW)
    backend.values[1][15] = "8:24"
    assert sheets.save_record(build_record(SAMPLE_RAW, TODAY), backend).startswith("Already in the sheet")
    with pytest.raises(NeedsConfirmation) as info:
        sheets.save_record({**build_record(SAMPLE_RAW, TODAY), "orders": 14}, backend)
    assert "Active" not in str(info.value)
    sheets.save_record(info.value.payload, backend)
    assert backend.values[1][15] == "8:24" and backend.values[1][8] == 14


def test_session_one_replaces_a_one_row_day_and_a_one_row_save_refuses_a_split_day():
    one, two = build_records(SPLIT_RAW, SPLIT_TODAY)
    backend = FakeBackend(HEADERS, build_row({**two, "session": None}))
    with pytest.raises(NeedsConfirmation, match="Row 2 already has 12/13/2026 session 1"):
        sheets.save_record(one, backend)
    backend = FakeBackend(HEADERS, build_row(one), build_row(two))
    with pytest.raises(StepError, match="split day"):
        sheets.save_record({**two, "session": None}, backend)


def test_reconcile_keeps_one_row_per_session():
    one, two = build_records(SPLIT_RAW, SPLIT_TODAY)
    plan = reconcile.plan([HEADERS, build_row(two), build_row(one), build_row(two)])
    assert plan.changes == ["Remove row 4: a duplicate of row 2 (12/13/2026 session 2).", "Put the rows in date order."]
    assert [r[16] for r in plan.rows] == [1, 2]


def test_a_split_days_break_is_not_estimated():
    one, two = build_records(SPLIT_RAW, SPLIT_TODAY)
    rows = [build_row(one), build_row(two)]
    sheet = estimate.build(HEADERS, TYPICAL + rows)
    est_one, est_two = sheet.rows[-2], sheet.rows[-1]
    assert est_one[5] == "-" and est_two[1] == "-" and est_one[-1] == est_two[-1] == ""

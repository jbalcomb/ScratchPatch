"""Home Jobs and Discord: Capture Channel, against a fake Home Runner."""

from datetime import datetime, timezone

import pytest

from taskdeck.core import StepError
from taskdeck.jobs.home_runner import bank_job, client, discord_job, follow, status_job
from taskdeck.shared.http import HttpError

SETTINGS = {"runner_url": "https://ws.tail.ts.net:8765", "runner_key": "k"}
NOW = datetime(2026, 10, 24, 12, 0, tzinfo=timezone.utc)

CHANNELS = [
    {"id": "100000000000000001", "name": "general", "type": "text", "guild_id": "9", "guild": "Home",
     "messages": 1234, "newest_at": "2026-10-24T11:00:00+00:00", "backfill": "partial", "error": None},
    {"id": "100000000000000002", "name": "general", "type": "text", "guild_id": "8", "guild": "Work",
     "messages": 0, "newest_at": None, "backfill": "not started", "error": None},
    {"id": "100000000000000003", "name": "dev-log", "type": "text", "guild_id": "8", "guild": "Work",
     "messages": 50, "newest_at": None, "backfill": "done", "error": None},
]


@pytest.fixture
def runner(monkeypatch):
    """Records calls; answers like Home Runner would."""
    calls = []

    def fake_request(method, url, json_body=None, headers=None, timeout=30):
        calls.append((method, url, json_body, headers))
        path = url.removeprefix(SETTINGS["runner_url"])
        if path == "/jobs":
            return [{"name": "discord-backfill", "title": "Discord: capture a channel's full history"}]
        if path == "/runs" and method == "POST" and json_body["job"] == "discord-channels":
            return {"id": 1, "status": "succeeded", "result": CHANNELS}
        if path == "/runs" and method == "POST":
            return {"id": 7, "job": json_body["job"], "status": "queued", "ahead": 1}
        if path.startswith("/runs?"):
            return [{"id": 7, "job": "discord-backfill", "status": "running", "params": {},
                     "started_at": "2026-10-24T11:50:00+00:00", "last_line": "channel 1: saved 100 messages"}]
        if path.startswith("/runs/7?"):
            return {"id": 7, "job": "discord-backfill", "status": "running", "params": {"channel": "1"},
                    "created_at": "2026-10-24T11:49:00+00:00", "started_at": "2026-10-24T11:50:00+00:00",
                    "finished_at": None, "exit_code": None, "log": ["a", "b"]}
        if path == "/runs/7/cancel":
            return {"id": 7, "status": "running"}
        raise AssertionError(f"unexpected {method} {path}")

    monkeypatch.setattr(client, "request", fake_request)
    return calls


@pytest.mark.parametrize("query,expected", [
    ("#dev-log", "100000000000000003"),
    ("  DEV-LOG ", "100000000000000003"),
    ("Home / #general", "100000000000000001"),
    ("work/general", "100000000000000002"),
    ("100000000000000002", "100000000000000002"),
])
def test_match_channel(query, expected):
    assert discord_job.match_channel(query, CHANNELS)["id"] == expected


@pytest.mark.parametrize("query,message", [
    ("general", "More than one channel"),
    ("dev-logs", "Did you mean: #dev-log"),
    ("199999999999999999", "No channel with that ID"),
])
def test_match_channel_explains_misses(query, message):
    with pytest.raises(StepError, match=message):
        discord_job.match_channel(query, CHANNELS)


def test_match_channel_with_nothing_discovered():
    with pytest.raises(StepError, match="hasn't recorded any channels"):
        discord_job.match_channel("general", [])


def test_preview_then_start_capture(runner):
    job = discord_job.PLUGIN
    report = job.run({"channel_query": "Home/general", "mode": discord_job.FULL}, settings=SETTINGS)
    assert report.ok, report.error
    rows = dict(report.result.rows)
    assert rows["Captured so far"] == "1,234 messages" and rows["History"] == "partial"
    assert report.result.payload == {"job": "discord-backfill", "channel": "100000000000000001", "name": "general"}
    assert runner[0][3] == {"Authorization": "Bearer k"}

    ok, message = job.try_commit(report.result.payload, SETTINGS)
    assert ok and message.startswith("Run #7 queued, 1 run(s) ahead")
    assert runner[-1][2] == {"job": "discord-backfill", "params": {"channel": "100000000000000001"}}


def test_new_only_on_unfinished_history_warns(runner):
    report = discord_job.PLUGIN.run({"channel_query": "Work / general", "mode": discord_job.NEW}, settings=SETTINGS)
    assert report.result.payload["job"] == "discord-sync"
    assert "isn't complete" in report.result.warning


def test_status_list_and_detail(runner):
    report = status_job.PLUGIN.run({"run": ""}, settings=SETTINGS)
    assert report.ok, report.error
    [(label, value)] = report.result.rows
    assert label == "#7 Discord: capture a channel's full history" and "saved 100 messages" in value
    assert report.result.payload is None  # no Cancel button on the list

    report = status_job.PLUGIN.run({"run": "#7"}, settings=SETTINGS)
    assert report.result.text == "a\nb" and report.result.payload == 7
    assert status_job.PLUGIN.try_commit(7, SETTINGS) == (True, "Stopping run #7.")


def test_home_jobs_says_which_runs_were_scheduled():
    run = {"status": "failed", "finished_at": "2026-10-24T11:55:00+00:00", "last_line": "x"}
    assert status_job.summary({**run, "source": "schedule"}, NOW) == "scheduled · failed 5 min ago · x"
    assert status_job.summary({**run, "source": None}, NOW) == "failed 5 min ago · x"


def test_status_line():
    run = {"status": "running", "started_at": "2026-10-24T09:30:00+00:00"}
    assert status_job.status_line(run, NOW) == "running for 2 h 30 min"
    assert status_job.status_line({"status": "queued", "ahead": 2}, NOW) == "queued, 2 ahead"
    assert client.ago("2026-10-20T10:00:00+00:00", NOW) == "4 days ago"
    assert status_job.status_line({"status": "failed", "finished_at": "2026-10-24T11:55:00+00:00"}, NOW) == "failed 5 min ago"


def test_wrong_key_and_unreachable_runner_explain_themselves(monkeypatch):
    def refuse(*a, **kw):
        raise HttpError("HTTP 401: missing or wrong key", 401)

    monkeypatch.setattr(client, "request", refuse)
    report = status_job.PLUGIN.run({}, settings=SETTINGS)
    assert not report.ok and "refused the runner key" in report.error

    def offline(*a, **kw):
        raise HttpError("Can't reach ws.tail.ts.net:8765: timed out")

    monkeypatch.setattr(client, "request", offline)
    assert "Tailscale connected" in client.test_connection(SETTINGS)


def test_settings_are_shared_and_required():
    assert discord_job.PLUGIN.settings_id == status_job.PLUGIN.id
    problems = status_job.PLUGIN.check_ready({"runner_url": "http://localhost:8765"})
    assert any("Runner key" in p.message for p in problems)
    assert any("phone itself" in p.message for p in problems)


LAST_BANK_RUN = {"id": "bofa-to-budget-20261224-132628", "status": "done", "started": "2026-12-24T13:26:28",
                 "seconds": 270, "error": None,
                 "result": {"accounts": {
                     "bills": {"status": "stored", "ok": True, "new": 7,
                               "message": "2026-12-24-BofA-CH-Bills-statement.csv: upload #20: 27 rows, 7 new"},
                     "savings": {"status": "stored", "ok": True, "new": 0, "message": "upload #22: 7 rows, 0 new"}},
                     "sheet": {"title": "Budget updated from bank data through 12/23", "written": False,
                               "text": "WEEK\nBALANCES", "warning": "Goes negative: Daily on 12/24."}}}
DRY_RUN = {**LAST_BANK_RUN, "id": "bofa-to-budget-20261224-140000", "started": "2026-12-24T14:00:00",
           "result": {"dry_run": True, "accounts": {}}}
WRITTEN = {"id": "budget-sheet-20261224-150000", "status": "done", "started": "2026-12-24T15:00:00", "error": None,
           "result": {"written": True, "title": "Budget updated from bank data through 12/23"}}


@pytest.fixture
def bank_runner(monkeypatch):
    """A fake Home Runner for Bank → Budget; ``state["runs"]`` is what GET /runs lists."""
    state = {"calls": [], "runs": [], "last": [DRY_RUN, LAST_BANK_RUN], "sheets": []}

    def fake_request(method, url, json_body=None, headers=None, timeout=30):
        path = url.removeprefix(SETTINGS["runner_url"])
        state["calls"].append((method, path, json_body))
        if path == "/runs" and method == "POST" and json_body["job"].endswith("-last"):
            records = state["last"] if json_body["job"] == "bank-to-budget-last" else state["sheets"]
            return {"id": 1, "status": "succeeded", "result": records}
        if path == "/runs" and method == "POST":
            return {"id": 9, "job": json_body["job"], "status": "queued", "ahead": 0}
        if path.startswith("/runs?"):
            return state["runs"]
        raise AssertionError(f"unexpected {method} {path}")

    monkeypatch.setattr(client, "request", fake_request)
    state["started"] = lambda: [c[2] for c in state["calls"] if c[2] and not c[2]["job"].endswith("-last")]
    return state


def tap_get_bank_data():
    """What the first button does in the app: (report, the background tasks it started)."""
    from taskdeck.core import Context

    started = []
    ctx = Context({}, services={"start_task": lambda title, work, **kw: started.append(title)})
    return bank_job.PLUGIN.run({}, ctx=ctx, settings=SETTINGS), started


def test_get_bank_data_starts_a_run_that_does_not_write_the_sheet(bank_runner):
    report, tasks = tap_get_bank_data()
    assert report.ok, report.error
    assert tasks == ["Bank run #9"] and report.result is None
    assert bank_runner["started"]() == [{"job": "bank-to-budget", "params": {"sheet": "preview"}}]


@pytest.mark.parametrize("job,title", [("bank-to-budget", "Bank run #8"), ("budget-sheet-write", "Budget sheet #8")])
def test_a_run_already_going_is_followed_not_started_twice(bank_runner, job, title):
    bank_runner["runs"] = [{"id": 8, "job": job, "status": "running"}]
    report, tasks = tap_get_bank_data()
    assert report.ok and tasks == [title]
    assert bank_job.PLUGIN.resume(SETTINGS).title == title
    ok, message = bank_job.PLUGIN.try_commit({"record": LAST_BANK_RUN["id"]}, SETTINGS)
    assert not ok and title in message and "Nothing was written" in message
    assert bank_runner["started"]() == []


def test_opening_the_tile_shows_the_last_budget_ready_to_write(bank_runner):
    """Dry runs don't count, the bank's file names stay out, and a budget already written isn't offered again."""
    result = bank_job.PLUGIN.resume(SETTINGS)
    rows = dict(result.rows)
    assert rows == {"Bank run": "done, 2026-12-24 13:26", "Bills": "7 new transactions", "Savings": "nothing new",
                    "Sheet": "not written yet"}
    assert result.title == "Budget updated from bank data through 12/23" and result.text == "WEEK\nBALANCES"
    assert result.warning == "Goes negative: Daily on 12/24."
    assert result.payload == {"record": LAST_BANK_RUN["id"]}

    bank_runner["sheets"] = [WRITTEN]
    result = bank_job.PLUGIN.resume(SETTINGS)
    assert result.payload is None and dict(result.rows)["Sheet"] == "written"
    bank_runner["sheets"] = [{**WRITTEN, "started": "2026-12-23T10:00:00"}]  # before that bank run
    assert bank_job.PLUGIN.resume(SETTINGS).payload

    bank_runner["last"] = [DRY_RUN]
    assert bank_job.PLUGIN.resume(SETTINGS) is None


def test_a_last_run_that_stopped_or_was_refused_has_nothing_to_write(bank_runner):
    bank_runner["last"] = [{"id": "r", "status": "failed", "started": "2026-12-24T12:31:52", "result": {},
                            "error": "flow bofa-transactions failed: no download finished within 60s. Screenshot: http://x"}]
    result = bank_job.PLUGIN.resume(SETTINGS)
    assert result.payload is None and result.warning == "no download finished within 60s."
    bank_runner["last"] = [{"id": "r", "status": "needs-attention", "started": "2026-12-24T12:31:52", "error": "x",
                            "result": {"accounts": {"bills": {"ok": False, "status": "error",
                                                              "message": "2026-BofA-CH-Bills.csv: days missing?"}}}}]
    result = bank_job.PLUGIN.resume(SETTINGS)
    assert result.payload is None and dict(result.rows)["Bills"] == "REFUSED: days missing?"


def test_write_to_sheet_only_writes_and_only_the_budget_on_screen(bank_runner):
    outcome = bank_job.PLUGIN.attempt_commit({"record": LAST_BANK_RUN["id"]}, SETTINGS)
    assert outcome.ok, outcome.message
    assert outcome.follow.title == "Budget sheet #9"
    assert bank_runner["started"]() == [{"job": "budget-sheet-write", "params": {}}]
    ok, message = bank_job.PLUGIN.try_commit({"record": "an-older-run"}, SETTINGS)
    assert not ok and "another bank run" in message
    assert len(bank_runner["started"]()) == 1


def test_runner_url_defaults_to_home_runner_on_imustai():
    settings = bank_job.PLUGIN.resolve_settings({"runner_key": "k"})
    assert settings["runner_url"] == "https://imustai.tailc54221.ts.net:8765"
    assert not bank_job.PLUGIN.check_ready(settings)


# ---- following a run live ----------------------------------------------------------------------

def follow_run(monkeypatch, answers, records=(), cancel_after=None, outcome=bank_job.bank_outcome):
    """Follow run 4 through ``answers`` (one per look; an exception is raised). Returns (task, what was shown, calls)."""
    from taskdeck.core import TaskManager

    shown, calls, answers = [], [], list(answers)
    tasks = TaskManager(start_thread=lambda fn: fn())

    def fake_request(method, url, json_body=None, headers=None, timeout=30):
        path = url.removeprefix(SETTINGS["runner_url"])
        calls.append((method, path))
        if path == "/runs":
            return {"id": 5, "status": "succeeded", "result": list(records)}
        if path == "/runs/4/cancel":
            return {"id": 4, "status": "running"}
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return {"id": 4, "started_at": datetime.now(timezone.utc).isoformat(), "log": [], **answer}

    def listen(task):
        shown.append((task.doing, task.fraction, task.note))
        if cancel_after and task.doing.startswith(cancel_after) and not task.cancel_requested:
            tasks.cancel(task)

    monkeypatch.setattr(client, "request", fake_request)
    monkeypatch.setattr("taskdeck.core.tasks.NOTIFY_EVERY", 0)
    tasks.listeners.append(listen)
    task = tasks.start("Bank run #4", "bank_to_budget",
                       lambda t: follow.follow(t, SETTINGS, 4, outcome, every=0.01))
    return task, shown, calls


SIGNING_IN = {"status": "running", "log": ["[1/6] Signing in to the bank"]}
BILLS = {"status": "running", "log": ["[1/6] Signing in to the bank", "[2/6] Downloading bills (account 1 of 3): open Download"]}


def test_following_a_run_shows_each_stage_and_how_it_went(monkeypatch):
    done = {"status": "succeeded", "log": ["[6/6] Working out the budget sheet", f"Done in 200s. Record: {LAST_BANK_RUN['id']}"]}
    offline = HttpError("Can't reach ws")
    task, shown, _ = follow_run(monkeypatch, [{"status": "queued", "ahead": 1}, SIGNING_IN, offline, BILLS, done], [LAST_BANK_RUN])
    assert task.status == "done", task.message
    doing = [d for d, _, _ in shown]
    assert "Waiting for another run to finish" in doing and "Signing in to the bank" in doing
    assert ("Downloading bills (account 1 of 3): open Download", 1 / 6, "") in shown
    assert any("still trying" in note for _, _, note in shown)  # a lost connection is said, and survived
    assert task.message == "Finished.\nBudget updated from bank data through 12/23\nGoes negative: Daily on 12/24."
    assert task.result.payload == {"record": LAST_BANK_RUN["id"]}  # the screen shows it, with Write to sheet


def test_following_the_sheet_being_written(monkeypatch):
    done = {"status": "succeeded", "log": ["[1/1] Writing the budget sheet", f"Record: {WRITTEN['id']}"]}
    task, _, _ = follow_run(monkeypatch, [done], [WRITTEN], outcome=bank_job.write_outcome)
    assert task.message == "Finished.\nWritten to the sheet. Budget updated from bank data through 12/23"
    assert task.result is None
    failed = {"status": "failed", "log": ["Record: s-1", "Stopped: x"]}
    record = {"id": "s-1", "status": "failed", "error": "Write to sheet: TimeLine has changed", "result": {}}
    task, _, _ = follow_run(monkeypatch, [failed], [record], outcome=bank_job.write_outcome)
    assert task.status == "failed" and task.message.startswith("Write to sheet: TimeLine has changed")


def test_following_a_failed_run_says_where_and_why(monkeypatch):
    record = {"id": "r-1", "status": "failed", "steps": [], "result": {},
              "error": "flow bofa-transactions failed: Navigation timeout of 45000 ms exceeded. Screenshot: http://x/y"}
    failed = {"status": "failed", "exit_code": 1, "log": [*SIGNING_IN["log"], "[2/6] Downloading account 1 of 3", "Record: r-1", "Stopped: x"]}
    task, _, _ = follow_run(monkeypatch, [failed], [record])
    assert task.status == "failed"
    assert task.message == ("Stopped at “Downloading account 1 of 3”. Navigation timeout of 45000 ms exceeded.\n"
                            "Nothing was stored.")


def test_a_run_that_failed_after_storing_says_what_was_stored(monkeypatch):
    record = {"id": "r-1", "status": "failed", "error": "the sheet step failed", "result": {"flow_run": "f"},
              "steps": [{"step": "store a.csv", "ok": True, "detail": "bills: stored as #20"}]}
    task, _, _ = follow_run(monkeypatch, [{"status": "failed", "log": ["Record: r-1"]}], [record])
    assert "Stored bills: stored as #20" in task.message and "Nothing was stored" not in task.message


def test_cancel_stops_the_run_itself(monkeypatch):
    task, _, calls = follow_run(monkeypatch, [SIGNING_IN, SIGNING_IN, {"status": "cancelled", "log": []}], cancel_after="Signing")
    assert calls.count(("POST", "/runs/4/cancel")) == 1
    assert task.status == "cancelled" and task.message.startswith("Cancelled.")


def test_following_gives_up_when_home_runner_stays_away_and_a_wrong_key_ends_it(monkeypatch):
    monkeypatch.setattr(follow, "GIVE_UP", 0.05)
    task, _, _ = follow_run(monkeypatch, [HttpError("Can't reach ws")] * 200)
    assert task.status == "failed" and "may still be going" in task.message
    task, _, calls = follow_run(monkeypatch, [HttpError("HTTP 401", 401)])
    assert task.status == "failed" and "refused the runner key" in task.message and len(calls) == 1

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from unittest import mock

from home_runner import registry, scheduled
from home_runner.runs import Runner
from home_runner.server import make_server

JOBS = """
[jobs.echo]
command = ["{python}", "-c", "import json, sys; print(json.dumps({'got': sys.argv[1]}))", "{word}"]
params = { word = '[a-z]+' }
quick = true

[jobs.slow]
command = ["{python}", "-c", "import time; print('started', flush=True); time.sleep(30)"]

[jobs.count]
command = ["{python}", "-c", "print('line 1'); print('line 2')"]

[jobs.fail]
command = ["{python}", "-c", "import sys; print('boom'); sys.exit(3)"]

[jobs.once]
title = "Once: only one at a time"
command = ["{python}", "-c", "import time; print('[2/3] Halfway', flush=True); time.sleep(0.3); print('Summary: 7 new')"]
exclusive = true
"""
KEY = "test-key"


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        (self.dir / "jobs.toml").write_text(JOBS, encoding="utf-8")
        self.start()

    def start(self):
        self.runner = Runner(registry.load(self.dir / "jobs.toml"), self.dir / "data")
        self.server = make_server(self.runner, KEY, "127.0.0.1", 0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        for run in self.runner.list(50):
            if run["status"] == "running":
                self.runner.cancel(run["id"])

    def call(self, method, path, body=None, key=KEY):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Authorization": f"Bearer {key}"} if key else {})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())

    def wait_for(self, run_id, *statuses, seconds=10):
        deadline = time.time() + seconds
        while time.time() < deadline:
            run = self.call("GET", f"/runs/{run_id}")[1]
            if run["status"] in statuses:
                return run
            time.sleep(0.1)
        self.fail(f"run {run_id} still {run['status']}")

    def test_health_needs_no_key_but_everything_else_does(self):
        self.assertEqual(self.call("GET", "/health", key=None)[0], 200)
        self.assertEqual(self.call("GET", "/jobs", key="wrong")[0], 401)
        status, jobs = self.call("GET", "/jobs")
        self.assertEqual(status, 200)
        self.assertEqual({j["name"] for j in jobs}, {"echo", "slow", "count", "fail", "once"})

    def test_quick_job_returns_parsed_output_and_stays_out_of_the_list(self):
        status, run = self.call("POST", "/runs", {"job": "echo", "params": {"word": "hello"}})
        self.assertEqual((status, run["status"], run["result"]), (200, "succeeded", {"got": "hello"}))
        self.assertEqual(self.call("GET", "/runs")[1], [])
        self.assertEqual([r["id"] for r in self.call("GET", "/runs?all=1")[1]], [run["id"]])

    def test_bad_params_and_unknown_jobs_are_refused(self):
        self.assertEqual(self.call("POST", "/runs", {"job": "echo", "params": {"word": "a; rm -rf /"}})[0], 400)
        self.assertEqual(self.call("POST", "/runs", {"job": "echo", "params": {}})[0], 400)
        self.assertEqual(self.call("POST", "/runs", {"job": "echo", "params": {"word": "a", "x": "y"}})[0], 400)
        self.assertEqual(self.call("POST", "/runs", {"job": "rm"})[0], 404)

    def test_queued_runs_go_one_at_a_time_and_can_be_cancelled(self):
        status, slow = self.call("POST", "/runs", {"job": "slow"})
        self.assertEqual((status, slow["status"]), (202, "queued"))
        self.wait_for(slow["id"], "running")
        _, waiting = self.call("POST", "/runs", {"job": "count"})
        waiting = self.call("GET", f"/runs/{waiting['id']}")[1]
        self.assertEqual((waiting["status"], waiting["ahead"]), ("queued", 1))

        self.call("POST", f"/runs/{slow['id']}/cancel")
        self.assertEqual(self.wait_for(slow["id"], "cancelled", "failed")["status"], "cancelled")
        done = self.wait_for(waiting["id"], "succeeded")
        self.assertEqual(done["log"], ["line 1", "line 2"])

    def test_failure_is_reported_with_its_log(self):
        _, run = self.call("POST", "/runs", {"job": "fail"})
        run = self.wait_for(run["id"], "failed")
        self.assertEqual((run["exit_code"], run["last_line"]), (3, "boom"))

    def test_runs_left_active_by_a_dead_runner_show_as_interrupted(self):
        # As the database looks after the runner died mid-run: a row still marked running.
        run_id = self.runner._insert("slow", {}, "running")
        self.server.shutdown()
        self.server.server_close()
        self.start()
        self.assertEqual(self.call("GET", f"/runs/{run_id}")[1]["status"], "interrupted")

    def test_an_exclusive_job_is_refused_while_one_is_going_and_runs_say_who_started_them(self):
        _, first = self.call("POST", "/runs", {"job": "once", "source": "schedule"})
        self.assertEqual(first["source"], "schedule")
        status, refused = self.call("POST", "/runs", {"job": "once"})
        self.assertEqual((status, refused["error"].split(" (")[1]), (409, f"run #{first['id']})"))
        self.wait_for(first["id"], "succeeded")
        status, second = self.call("POST", "/runs", {"job": "once"})
        self.assertEqual((status, second["source"]), (202, None))
        self.assertEqual(self.call("POST", "/runs", {"job": "count", "source": "x"})[0], 400)

    def test_history_from_before_schedules_is_kept(self):
        self.wait_for(self.call("POST", "/runs", {"job": "count"})[1]["id"], "succeeded")
        with self.runner._lock:
            self.runner._db.execute("ALTER TABLE runs DROP COLUMN source")
            self.runner._db.commit()
        self.server.shutdown()
        self.server.server_close()
        self.start()
        self.assertEqual([(r["job"], r["source"]) for r in self.call("GET", "/runs")[1]], [("count", None)])

    # ---- what a timer runs

    def scheduled(self, job, url=None, start_within=60, key=KEY):
        sent = []
        with mock.patch.object(scheduled, "EVERY", 0.05), mock.patch.object(scheduled, "LOST_AFTER", 0.3):
            code = scheduled.main(url or self.base, key, job, {}, start_within, lambda t: sent.append(t) or True)
        return code, sent, self.call("GET", "/runs")[1] if url is None else None

    def test_scheduled_run_is_followed_and_reported_once(self):
        code, sent, runs = self.scheduled("once")
        self.assertEqual((code, sent), (0, ["Flow 'Once' succeeded\n7 new"]))
        self.assertEqual([(r["job"], r["source"]) for r in runs], [("once", "schedule")])

    def test_scheduled_failure_is_reported_and_not_tried_again(self):
        code, sent, runs = self.scheduled("fail")
        self.assertEqual((code, sent, len(runs)), (1, ["Flow 'fail' failed\nboom"], 1))

    def test_scheduled_run_does_not_join_or_repeat_one_that_is_going(self):
        going = self.call("POST", "/runs", {"job": "once"})[1]["id"]
        code, sent, runs = self.scheduled("once")
        self.assertEqual((code, len(runs)), (1, 1))
        self.assertIn(f"didn't start\nHome Runner refused it: once is already", sent[0])
        self.assertIn(f"run #{going}", sent[0])

    def test_scheduled_run_stuck_in_the_queue_is_cancelled(self):
        slow = self.call("POST", "/runs", {"job": "slow"})[1]["id"]
        code, sent, runs = self.scheduled("once", start_within=0.2)
        self.assertEqual((code, runs[0]["job"], runs[0]["status"]), (1, "once", "cancelled"))
        self.assertIn("kept Home Runner busy", sent[0])
        self.call("POST", f"/runs/{slow}/cancel")

    def test_scheduled_says_when_home_runner_is_down_or_refuses_the_key(self):
        code, sent, _ = self.scheduled("once", url="http://127.0.0.1:9")
        self.assertEqual(code, 1)
        self.assertIn("Flow 'once' didn't start\nHome Runner isn't answering", sent[0])
        code, sent, runs = self.scheduled("once", key="wrong")
        self.assertIn("missing or wrong key", sent[0])
        self.assertEqual(runs, [])

    def test_scheduled_says_when_home_runner_goes_away_during_the_run(self):
        real = scheduled.Api.call

        def call(api, method, path, body=None):
            if path.startswith("/runs/"):
                raise ConnectionResetError("gone")
            return real(api, method, path, body)

        with mock.patch.object(scheduled.Api, "call", call):
            code, sent, runs = self.scheduled("once")
        self.assertEqual((code, len(runs)), (1, 1))
        self.assertIn("stopped answering during run", sent[0])

    def test_notification_is_retried_only_when_that_can_help(self):
        class SendFailed(Exception):
            def __init__(self, status):
                self.status = status

        tries = []

        def send(creds, channel, text, ttl_s):
            tries.append(channel)
            raise SendFailed(statuses.pop(0))

        client = mock.Mock(SendFailed=SendFailed, send=send)
        with mock.patch.dict("sys.modules", {"crossmess": mock.Mock(client=client)}), \
                mock.patch.object(scheduled, "SEND_WAITS", (0, 0, 0)):
            statuses = [None, 502, None]
            self.assertFalse(scheduled.crossmess("flows", "x")("hi"))
            self.assertEqual(len(tries), 3)
            statuses = [401]
            self.assertFalse(scheduled.crossmess("flows", "x")("hi"))
            self.assertEqual(len(tries), 4)

    def test_config_with_an_undeclared_placeholder_is_rejected(self):
        bad = self.dir / "bad.toml"
        bad.write_text('[jobs.x]\ncommand = ["echo", "{oops}"]\n', encoding="utf-8")
        with self.assertRaises(ValueError):
            registry.load(bad)


class ShippedJobsTests(unittest.TestCase):
    """The jobs.toml in this folder: it loads, its folders exist, and the bank job only takes its two modes."""

    def setUp(self):
        self.jobs = registry.load(Path(__file__).resolve().parents[1] / "jobs.toml")

    def test_bank_job_takes_only_preview_or_write(self):
        job = self.jobs["bank-to-budget"]
        self.assertFalse(job.quick)
        self.assertTrue(job.exclusive)
        self.assertEqual(job.argv({"sheet": "write"})[1:], ["-m", "flow_maker", "run", "bofa-to-budget", "--sheet", "write"])
        for bad in ({}, {"sheet": "skip"}, {"sheet": "write --dry-run"}, {"sheet": "write", "only": "Daily"}):
            with self.assertRaises(registry.BadRequest):
                job.argv(bad)

    def test_flow_maker_jobs_point_at_its_code(self):
        for name in ("bank-to-budget", "bank-to-budget-last", "budget-sheet-write", "budget-sheet-last"):
            self.assertTrue((self.jobs[name].cwd / "flow_maker" / "__main__.py").is_file(), name)

    def test_weekly_timer_runs_the_bank_job_once_with_parameters_it_takes(self):
        units = Path(__file__).resolve().parents[1] / "systemd"
        service = (units / "bank-to-budget-weekly.service").read_text(encoding="utf-8")
        timer = (units / "bank-to-budget-weekly.timer").read_text(encoding="utf-8")
        self.assertIn(" scheduled bank-to-budget sheet=write --notify flows ", service)
        self.assertTrue(self.jobs["bank-to-budget"].argv({"sheet": "write"}))
        for line in ("RefuseManualStart=yes", "Restart=no"):
            self.assertIn(line, service.splitlines())
        self.assertIn("Persistent=false", timer.splitlines())
        self.assertIn("OnCalendar=Wed *-*-* 05:00:00 America/New_York", timer.splitlines())

    def test_writing_the_sheet_never_runs_the_bank_pipeline(self):
        job = self.jobs["budget-sheet-write"]
        self.assertFalse(job.quick)
        self.assertEqual(job.argv({})[1:], ["-m", "flow_maker", "sheet", "--write"])


if __name__ == "__main__":
    unittest.main()

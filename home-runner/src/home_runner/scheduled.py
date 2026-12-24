"""`python -m home_runner scheduled JOB [name=value ...]`: what a timer runs.

Starts the job through Home Runner like a tap in TaskDeck (same queue, record and log, marked as scheduled),
follows it to its end, and reports every ending to the phone through CrossMess (--notify, --creds).

It starts the job once. Nothing here starts it again, whatever happens: only the watching and the notification
are retried. A job says what to report by printing lines starting "Summary: "; without any, its last line is used.
"""

import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CROSSMESS = Path(__file__).resolve().parents[3] / "CrossMess" / "src"
ACTIVE = ("queued", "running")
STAGE = re.compile(r"\[\d+/\d+\] (.+)")
SUMMARY = "Summary: "
EVERY = 5.0          # seconds between looks at the run
LOST_AFTER = 600.0   # seconds without an answer before giving up watching
SEND_WAITS = (0, 10, 60, 300)  # seconds before each try to send the notification (CrossMess/SENDING.md)
MAX_TEXT = 1200


class NotStarted(Exception):
    """The run didn't start. The message says why."""


def main(url, key, job, params, start_within, send=None):
    """0 if the run succeeded and that was reported. ``send(text)`` returns whether the message went out."""
    api = Api(url, key)
    name = job
    try:
        name = api.title(job)
        title, lines, ok = watch(api, api.start(job, params), start_within)
    except NotStarted as error:
        title, lines, ok = "didn't start", [str(error)], False
    except Exception as error:  # a bug here must not look like a quiet week
        title, lines, ok = "couldn't be followed", [f"{type(error).__name__}: {error}", "See Home Jobs."], False
    text = f"Flow '{name}' {title}\n" + "\n".join(lines)[:MAX_TEXT]
    print(text, flush=True)
    return 0 if (send is None or send(text)) and ok else 1


class Api:
    def __init__(self, url, key):
        self.url, self.key = url.rstrip("/"), key

    def call(self, method, path, body=None):
        request = urllib.request.Request(self.url + path, method=method,
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Authorization": f"Bearer {self.key}"})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read())

    def title(self, job):
        """The job's short name: its title up to the colon."""
        try:
            return next(j["title"] for j in self.call("GET", "/jobs") if j["name"] == job).split(":")[0]
        except (OSError, ValueError, StopIteration):
            return job

    def start(self, job, params):
        try:
            return self.call("POST", "/runs", {"job": job, "params": params, "source": "schedule"})["id"]
        except urllib.error.HTTPError as error:
            try:
                why = json.loads(error.read())["error"]
            except (ValueError, KeyError, TypeError):
                why = f"HTTP {error.code}"
            raise NotStarted(f"Home Runner refused it: {why}") from None
        except urllib.error.URLError as error:  # never got through
            raise NotStarted(f"Home Runner isn't answering ({error.reason}).") from None
        except (OSError, ValueError) as error:  # sent, but no proper answer: it may have been queued
            raise NotStarted(f"Home Runner didn't confirm it ({error}). It may be running anyway: see Home Jobs.") from None


def watch(api, run_id, start_within):
    """Follow the run to its end: (how it went, lines about it, whether it succeeded)."""
    began = answered = time.monotonic()
    while True:
        try:
            run = api.call("GET", f"/runs/{run_id}?tail=200")
            answered = time.monotonic()
            if run["status"] == "queued" and answered - began > start_within:
                # Something long is ahead of it. Better not at all than at some odd time of day.
                if api.call("POST", f"/runs/{run_id}/cancel")["status"] == "cancelled":
                    raise NotStarted(f"Other jobs kept Home Runner busy for {start_within / 60:.0f} minutes, "
                                     f"so run #{run_id} was cancelled.")
            if run["status"] not in ACTIVE:
                return ending(run)
        except (OSError, ValueError):  # e.g. Home Runner is restarting
            if time.monotonic() - answered > LOST_AFTER:
                return "couldn't be followed", [f"Home Runner stopped answering during run #{run_id}. "
                                                "It may still be going: see Home Jobs."], False
        time.sleep(EVERY)


def ending(run):
    log, status = run.get("log") or [], run["status"]
    lines = [line[len(SUMMARY):] for line in log if line.startswith(SUMMARY)]
    if status == "succeeded":
        return "succeeded", lines or [run.get("last_line") or ""], True
    at = next((m[1] for line in reversed(log) if (m := STAGE.fullmatch(line.strip()))), None)
    lines = ([f"Stopped at: {at}"] if at else []) + (lines or [run.get("last_line") or "It left no log."])
    if status == "interrupted":
        lines.insert(0, "Home Runner restarted during the run.")
    return {"failed": "failed", "cancelled": "was cancelled", "interrupted": "was cut off"}.get(status, status), lines, False


def crossmess(channel, credentials):
    """send(text) through CrossMess. Needs the `cryptography` package; a failure is printed, never raised."""
    def send(text):
        try:
            sys.path.insert(0, str(CROSSMESS))
            from crossmess import client
            sender = client.Credentials.load(Path(credentials).expanduser())
        except Exception as error:
            print(f"notification not sent: {type(error).__name__}: {error}", file=sys.stderr)
            return False
        for wait in SEND_WAITS:
            time.sleep(wait)
            try:
                client.send(sender, channel, text, ttl_s=86400)
                return True
            except client.SendFailed as error:
                print(f"notification not sent: {error}", file=sys.stderr, flush=True)
                if error.status not in (None, 429, 502):  # trying again won't help
                    return False
        return False
    return send

"""Follow a Home Runner run to its end, as a background task: what it is doing now, then how it went.

A job says where it is by printing lines like "[2/6] Downloading bills (account 1 of 3)"; the latest one is
shown. A job that prints none just shows that it is running. Losing the connection doesn't stop the run, so
following it only stops after GIVE_UP seconds without an answer.
"""

import re
import time

from taskdeck.core import Cancelled, Result, StepError

from . import client
from .status_job import status_line

EVERY = 3.0  # seconds between looks
GIVE_UP = 300.0
STAGE = re.compile(r"\[(\d+)/(\d+)\] (.+)")
RECORD = re.compile(r"Record: (\S+)")


def stage(run):
    """(number, total, words) from the run's latest stage line, or None."""
    return next(((int(m[1]), int(m[2]), m[3]) for line in reversed(run.get("log") or [])
                 if (m := STAGE.fullmatch(line.strip()))), None)


def record_id(run):
    return next((m[1] for line in reversed(run.get("log") or []) if (m := RECORD.search(line))), None)


def follow(task, settings, run_id, outcome=None, every=None):
    """``outcome(settings, run, stopped_at)`` words the ending; without it, the run's last line does. It may
    return a Result for a run that succeeded: the job screen shows that, with its commit button."""
    every = EVERY if every is None else every
    lost, asked_to_stop = None, False
    while True:
        try:
            if task.cancel_requested and not asked_to_stop:
                client.call(settings, "POST", f"/runs/{run_id}/cancel")
                asked_to_stop = True
            run = client.call(settings, "GET", f"/runs/{run_id}?tail=60")
        except client.Unreachable:
            lost = lost or time.monotonic()
            if time.monotonic() - lost > GIVE_UP:
                raise StepError(f"Home Runner hasn't answered for {client.duration(GIVE_UP)}. Run #{run_id} may "
                                "still be going: open this again to see.") from None
            task.set_note("Can't reach Home Runner. The run carries on; still trying…")
            _pause(task, every, True)  # no shortcut: a Cancel is sent when it answers again
            continue
        lost = None
        at = stage(run)
        if run["status"] not in client.ACTIVE:
            return _finish(task, settings, run, at[2] if at else "", outcome)
        if run["status"] == "queued":
            task.say("Waiting for another run to finish", status_line(run))
        else:
            number, total, words = at or (1, 0, "Starting")
            task.say(words, status_line(run).capitalize(), number - 1, total)
        _pause(task, every, asked_to_stop)


def _finish(task, settings, run, stopped_at, outcome):
    text = ""
    if outcome:
        try:
            text = outcome(settings, run, stopped_at)
        except StepError:  # the ending is known even if its details can't be fetched
            pass
    status = run["status"]
    if isinstance(text, Result):
        task.result = text
        text = "\n".join(filter(None, (text.title, text.warning)))  # for the notification and History
    if status == "succeeded":
        return "Finished.\n" + text if text else "Finished."
    if status == "cancelled":
        raise Cancelled("Cancelled." + (f"\n{text}" if text else ""))
    if status == "interrupted":
        raise StepError("Home Runner restarted during the run, so it was cut off." + (f"\n{text}" if text else ""))
    raise StepError(text or (run.get("last_line") or f"Failed (exit code {run.get('exit_code')})."))


def _pause(task, seconds, asked_to_stop):
    """Wait, but react to Cancel at once."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and (asked_to_stop or not task.cancel_requested):
        time.sleep(min(0.2, seconds))

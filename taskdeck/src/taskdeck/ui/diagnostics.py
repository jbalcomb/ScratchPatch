"""Copies task and job-run traces (taskdeck.core.trace) to Google Drive as they grow, for analysis away from
the phone. The files on the phone are the record; this only mirrors them.

A sync looks at every local trace and uploads the ones that changed since their last upload
(replacing the earlier copy) into "TaskDeck diagnostics" in My Drive. It runs when a task ends,
every few minutes while tasks run, and when TaskDeck starts (catching up on anything a closed or
killed app didn't get to). It needs Google Drive connected (and the credentials unlocked);
otherwise, or on any error, it simply tries again next time. It ignores the jobs' Wi-Fi-only
setting: traces are small.
"""

from __future__ import annotations

import shutil
import threading
import time
import traceback
from datetime import datetime
from typing import TYPE_CHECKING, Any

from taskdeck.core import trace_report
from taskdeck.shared import dates
from taskdeck.core.trace import TraceStore

if TYPE_CHECKING:
    from .app import TaskDeckApp

FOLDER = "TaskDeck diagnostics"
SYNCED = "diagnostics:synced"  # store: {file name: [size, Drive file id, summary's Drive file id]}
FOLDER_ID = "diagnostics:folder"
STATUS = "diagnostics:status"  # store: {"ok": last successful upload (Unix time), "problem": why the last one didn't}
EVERY = 120.0  # seconds between syncs while a task runs


class DiagnosticsSync:
    def __init__(self, app: "TaskDeckApp", traces: TraceStore, *more: TraceStore):
        self.app = app
        self.stores = (traces, *more)  # background tasks', and job runs' (Parse, Save)
        self._lock = threading.Lock()
        self._again = False
        self._timer: threading.Event | None = None
        self.last_error = ""

    # ---- when to sync -------------------------------------------------------------------------------

    def on_task(self, task: Any) -> None:
        """Task listener: keep a periodic sync going while tasks run; sync once more when they end."""
        if self.app.tasks.running():
            if self._timer is None:
                self._timer = stop = threading.Event()
                threading.Thread(target=self._every, args=(stop,), daemon=True).start()
        else:
            if self._timer is not None:
                self._timer.set()
                self._timer = None
            if not task.running:
                self.sync_soon()

    def _every(self, stop: threading.Event) -> None:
        while not stop.wait(EVERY):
            self.sync()

    def sync_soon(self) -> None:
        threading.Thread(target=self.sync, daemon=True).start()

    # ---- the sync -------------------------------------------------------------------------------------

    def sync(self) -> int:
        """Upload changed traces; returns how many were uploaded. Never raises."""
        if not self._lock.acquire(blocking=False):
            self._again = True  # one is running: run once more after it
            return 0
        uploaded = 0
        try:
            while True:
                self._again = False
                uploaded += self._sync_once()
                if not self._again:
                    return uploaded
        except Exception as exc:  # no connection, signed out, Drive full...: try again next time
            self.last_error = f"{type(exc).__name__}: {exc}"
            self._status(problem=f"Upload failed: {exc}")
            return uploaded
        finally:
            self._lock.release()

    def _sync_once(self) -> int:
        google = self.app.google
        if not google.connected:
            self._status(problem="Google Drive isn't connected (Accounts, above)")
            return 0
        if google.locked:
            self._status(problem="Waiting for the credentials to be unlocked")
            return 0
        synced: dict[str, list] = dict(self.app.store.get(SYNCED) or {})
        local = {p.name: p for store in self.stores for p in store.files()}
        changed = [p for name, p in local.items() if (synced.get(name) or [None])[0] != p.stat().st_size]
        for name in [n for n in synced if n not in local]:  # pruned on the phone; the Drive copy stays
            del synced[name]
        if not changed:
            self.app.store.set(SYNCED, synced)
            self._status(problem="")
            return 0
        drive = google.drive()
        folder = self._folder(drive)
        snapshot_dir = self.app.temp_dir / "diagnostics"
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        count = 0
        there: dict[str, str] | None = None  # files already in the folder, by name: looked up once, if needed
        try:
            for path in changed:
                snap = snapshot_dir / path.name  # a still-growing file is copied, so its size holds still
                shutil.copyfile(path, snap)
                size = snap.stat().st_size
                _, old_id, old_summary = (list(synced.get(path.name) or []) + [None, None, None])[:3]
                if not (old_id and old_summary):
                    # Not recorded, but maybe there already: an upload whose answer was lost (the connection
                    # dropped after Drive saved it) is replaced, not copied a second time.
                    if there is None:
                        there = drive.children(folder)[1]
                    old_id = old_id or there.get(path.name)
                    old_summary = old_summary or there.get(path.stem + ".summary.txt")
                file_id = self._upload(drive, snap, folder, path.name, old_id)
                synced[path.name] = [size, file_id, old_summary]  # recorded at once: replaced next time, not copied
                self.app.store.set(SYNCED, synced)
                count += 1
                # A short readable report next to it (a long trace is too big to read through quickly).
                summary = snapshot_dir / (path.stem + ".summary.txt")
                try:
                    text = trace_report.report(trace_report.load(snap))
                except Exception:  # a report bug must not stop the traces themselves from syncing
                    text = "Couldn't summarize this trace:\n" + traceback.format_exc()
                summary.write_text(f"{path.name}\n{text}\n", encoding="utf-8")
                synced[path.name][2] = self._upload(drive, summary, folder, summary.name, old_summary)
                self.app.store.set(SYNCED, synced)
        finally:
            shutil.rmtree(snapshot_dir, ignore_errors=True)
        self.last_error = ""
        self._status(ok=time.time(), problem="")
        return count

    # ---- what Settings shows ---------------------------------------------------------------------------

    def _status(self, **changes: Any) -> None:
        try:
            self.app.store.set(STATUS, {**(self.app.store.get(STATUS) or {}), **changes})
        except Exception:  # the status line must never break a sync
            pass

    def waiting(self) -> int:
        """Traces not yet copied to Drive, or grown since their last copy."""
        synced = self.app.store.get(SYNCED) or {}
        return sum(1 for store in self.stores for p in store.files()
                   if (synced.get(p.name) or [None])[0] != p.stat().st_size)

    def status_text(self) -> str:
        """For Settings: ``3 traces waiting · last copied Dec 20, 14:05 · Google Drive isn't connected``."""
        status = self.app.store.get(STATUS) or {}
        n = self.waiting()
        parts = [f"{n} trace{'s' * (n != 1)} waiting" if n else "All traces copied"]
        if status.get("ok"):
            parts.append("last copied " + dates.strftime(datetime.fromtimestamp(status["ok"]), "%b %-d, %H:%M"))
        else:
            parts.append("nothing copied yet")
        if status.get("problem"):
            parts.append(status["problem"])
        return " · ".join(parts)

    @staticmethod
    def _upload(drive: Any, path: Any, folder: str, name: str, old_id: str | None) -> str:
        try:
            return drive.upload(path, folder, name, replace=old_id)
        except Exception:
            if not old_id:
                raise
            return drive.upload(path, folder, name)  # the old copy was deleted in Drive

    def _folder(self, drive: Any) -> str:
        known = self.app.store.get(FOLDER_ID)
        folders, _ = drive.children("root")
        if known and known in folders.values():
            return known
        folder_id = folders.get(FOLDER) or drive.create_folder(FOLDER).id
        self.app.store.set(FOLDER_ID, folder_id)
        return folder_id

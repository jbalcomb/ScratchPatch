"""Generic job screen: a form built from the plugin's fields, a run button,
live pipeline progress and the result."""

from __future__ import annotations

import asyncio
import re
import traceback
from pathlib import Path
from typing import TYPE_CHECKING, Any

import flet as ft

from taskdeck.core import GOOGLE_ACCOUNT, Context, FieldKind, Follow, JobPlugin, Problem, Result, RunReport, Stage, Task
from taskdeck.core.tasks import CANCELLED, DONE, FAILED
from taskdeck.core.trace import run_trace
from taskdeck.shared import http
from taskdeck.shared import photos
from taskdeck.shared.gdrive import DriveLocation

from . import task_view, thumbnails
from .common import plugin_icon, screen_view
from .file_browser import FileBrowser
from .camera_capture import CameraCapture
from .photo_picker import PhotoPicker
from .forms import FieldControl

if TYPE_CHECKING:
    from .app import TaskDeckApp

STAGE_COLOR = {
    Stage.VALIDATE: ft.Colors.AMBER,
    Stage.PREPARE: ft.Colors.BLUE,
    Stage.EXECUTE: ft.Colors.GREEN,
    Stage.PRESENT: ft.Colors.PURPLE,
}



URL = re.compile(r"https?://[^\s<>\"')]+[^\s<>\"').,;:!?]")

class JobScreen:
    def __init__(self, app: "TaskDeckApp", plugin: JobPlugin, preset: dict[str, Any] | None = None):
        self.app = app
        self.plugin = plugin
        self.pipeline = plugin.build_pipeline()
        self.ctx: Context | None = None
        # Bumped whenever an input changes; a preview from an older generation can't be committed.
        self.generation = 0
        self.payload: Any = None
        self.has_output = False
        # A preset (quick action, history entry) wins; otherwise restore what was typed last time.
        draft = {} if preset else app.drafts.get(plugin.id)
        initial = preset or draft

        self.fields = {
            f.name: FieldControl(f, initial.get(f.name, f.default), on_change=self.invalidate, on_submit=self.run,
                                 browse=self._browse_file, camera=self._take_photos)
            for f in plugin.fields
        }
        # Notes under fields that depend on the inputs (JobPlugin.field_notes), e.g. where the output goes.
        self.notes = {name: ft.Text("", size=13, color=ft.Colors.ON_SURFACE_VARIANT, selectable=True, visible=False)
                      for name in self.fields}
        restored = any(initial.get(f.name) not in (None, "", f.default) for f in plugin.fields) and bool(draft)
        self.run_button = ft.FilledButton(plugin.run_label, icon=ft.Icons.PLAY_ARROW, on_click=self.run, height=52)
        # Readiness: problems found before running (missing settings, unreadable key, sheet headers...).
        self.readiness = ft.Column(spacing=8)
        self.problems: list[Problem] = []
        self.checking = False
        self.cancel_button = ft.TextButton("Cancel", visible=False, on_click=self.cancel, height=52)
        self.clear_button = ft.TextButton("Clear", icon=ft.Icons.CLEAR_ALL, on_click=self.clear, height=52)
        self.progress = ft.ProgressBar(value=0, visible=False)
        self.status = ft.Text("Restored what you entered last time." if restored else "", size=12,
                              color=ft.Colors.ON_SURFACE_VARIANT)
        self.output = ft.Column(spacing=8)
        # Long work a job handed to a background task (e.g. a Google Drive upload): its progress, then outcome.
        self.task_box = ft.Column(spacing=8, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
        tasks = getattr(app, "tasks", None)
        latest = tasks.latest(plugin.id) if tasks else None
        self.task: Task | None = latest if latest and latest.running else None
        self._shown_result: Task | None = None  # the finished task whose Result is on screen (see _on_task)
        self._retries: dict[int, tuple] = {}  # task id -> (title, work, button label), see _start_task
        if tasks:
            tasks.listeners.append(self._on_task)
        self.steps_list = ft.Column([self._step_row(s) for s in self.pipeline], spacing=2)

        self.pin_button = ft.IconButton(
            icon=ft.Icons.PUSH_PIN_OUTLINED,
            selected_icon=ft.Icons.PUSH_PIN,
            selected=app.favorites.is_pinned(plugin.id),
            tooltip="Pin to Home",
            on_click=self.toggle_pin,
        )
        actions: list[ft.Control] = [self.pin_button]
        if plugin.settings:
            actions.append(ft.IconButton(ft.Icons.TUNE, tooltip="Job settings", on_click=lambda e: app.open_settings(plugin.id)))
        actions.append(ft.IconButton(ft.Icons.SEARCH, tooltip="Command palette (Ctrl+K)", on_click=lambda e: app.palette.show()))

        self.view = screen_view(
            route=f"/job/{plugin.id}",
            appbar=ft.AppBar(title=ft.Text(plugin.title), actions=actions),
            controls=[
                ft.Row(
                    [
                        ft.Icon(plugin_icon(plugin), color=ft.Colors.PRIMARY),
                        ft.Text(plugin.description, color=ft.Colors.ON_SURFACE_VARIANT, expand=True),
                    ]
                ),
                self.readiness,
                *self._form_controls(),
                ft.Row([self.run_button, self.cancel_button, self.clear_button]),
                self.progress,
                ft.Semantics(content=self.status, live_region=True),
                ft.Semantics(content=self.output, live_region=True),
                self.task_box,
                ft.ExpansionTile(
                    title=ft.Text("Pipeline", size=14),
                    subtitle=ft.Text(" › ".join(s.value for s in self.pipeline.shape), size=12),
                    controls=[ft.Container(self.steps_list, padding=ft.Padding.only(left=16, bottom=8))],
                    leading=ft.Icon(ft.Icons.ACCOUNT_TREE_OUTLINED),
                ),
            ],
        )
        self._render_task()
        self._render_notes()

    def _form_controls(self) -> list[ft.Control]:
        """The fields in order, with each run of fields that share a ``Field.group`` in one outlined box headed by
        the group's name (Daily, Bills and Save in "Bank exports")."""
        out: list[ft.Control] = []
        group, box = "", None
        for name, fc in self.fields.items():
            parts = [fc.control, self.notes[name]]
            this = getattr(fc.field, "group", "")
            if not this:
                out += parts
                group = ""
                continue
            if this != group:
                group, box = this, ft.Column(spacing=8, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
                out.append(ft.Container(
                    ft.Column([ft.Text(this, weight=ft.FontWeight.W_600), box], spacing=8,
                              horizontal_alignment=ft.CrossAxisAlignment.STRETCH),
                    padding=12, border_radius=12, border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT)))
            box.controls += parts
        return out

    # ---- readiness ------------------------------------------------------------------

    @property
    def blocked(self) -> bool:
        # Not while the online check runs: it's a courtesy, and the job's own requests report their errors
        # (docs/DECISIONS.md, "Online checks never make you wait").
        return any(p.blocking for p in self.problems) or bool(self.task and self.task.running)

    def check_ready(self) -> None:
        """Run the job's checks: offline ones now, network ones in the background."""
        self._render_notes()  # also called on return from the job's settings, which notes may use
        vault = getattr(self.app, "vault", None)
        if vault and vault.needs_unlock(self.plugin.settings_id):
            self.problems = [Problem("Your saved credentials are locked. Unlock them with your fingerprint.", fix="unlock")]
            self.checking = False
            self._render_readiness()
            return
        settings = self.plugin.resolve_settings(self.app.job_settings(self.plugin.id))
        self.problems = self.plugin.check_ready(settings)
        has_online = type(self.plugin).check_ready_online is not JobPlugin.check_ready_online
        network = getattr(self.app, "network", None)
        if has_online and network and network.wifi_only(self.plugin.settings_id) and not network.on_wifi:
            has_online = False  # Wi-Fi only: the online checks wait too
            self.problems = self.problems + [Problem("Wi-Fi only is on: connect to Wi-Fi to check the connection. "
                                                     "Running waits for Wi-Fi.", blocking=False, fix="recheck")]
        self.checking = has_online and not any(p.blocking for p in self.problems)
        self._render_readiness()
        if self.checking:
            def work():
                try:
                    found = self.plugin.check_ready_online(settings)
                except Exception as exc:  # a broken check must not lock the job
                    found = [Problem(f"Couldn't finish checking: {type(exc).__name__}: {exc}", blocking=False, fix="recheck")]
                fixes = {k: v for p in found if p.settings for k, v in p.settings.items()}
                if fixes:  # settings the check found that work: keep them, so the next run needs no lookup
                    self.app.save_job_settings(self.plugin.id, {**self.app.job_settings(self.plugin.id), **fixes})
                self.problems = self.problems + [p for p in found if not p.ok]
                self.checking = False
                self._render_readiness()
                self._update()
                if not self.blocked:
                    self._resume(settings)

            self.app.page.run_thread(work)

    def _render_readiness(self) -> None:
        self.run_button.disabled = self.blocked
        if self.checking:
            self.readiness.controls = [ft.Row([ft.ProgressRing(width=16, height=16, stroke_width=2),
                                               ft.Text("Checking that everything this job needs is ready…", size=13)])]
            return
        if not self.problems:
            self.readiness.controls = []
            return
        blocking = [p for p in self.problems if p.blocking]
        title = "Before you can run this job:" if blocking else "Heads up:"
        buttons = []
        if any(p.fix == "unlock" for p in self.problems):
            buttons.append(ft.FilledButton("Unlock", icon=ft.Icons.FINGERPRINT,
                                           on_click=lambda e: self.app.page.run_task(self.app.unlock, self.recheck)))
        if any(p.fix == "settings" for p in self.problems) and self.plugin.settings:
            buttons.append(ft.FilledTonalButton("Open settings", icon=ft.Icons.TUNE,
                                                on_click=lambda e: self.app.open_settings(self.plugin.id)))
        for job_id in dict.fromkeys(p.fix[4:] for p in self.problems if p.fix.startswith("job:")):
            other = self.app.registry.get(job_id)
            if other:
                buttons.append(ft.FilledTonalButton(other.title, icon=plugin_icon(other),
                                                    on_click=lambda e, j=job_id: self.app.open_job(j)))
        buttons.append(ft.TextButton("Check again", icon=ft.Icons.REFRESH, on_click=lambda e: self.recheck()))
        color = ft.Colors.ON_ERROR_CONTAINER if blocking else ft.Colors.ON_SURFACE
        self.readiness.controls = [ft.Container(
            ft.Column([
                ft.Text(title, weight=ft.FontWeight.W_600, color=color),
                *[ft.Text(f"• {p.message}", color=color, selectable=True) for p in self.problems],
                ft.Row(buttons, wrap=True),
            ], spacing=6),
            bgcolor=ft.Colors.ERROR_CONTAINER if blocking else ft.Colors.SURFACE_CONTAINER_HIGH,
            border_radius=12,
            padding=12,
        )]

    def recheck(self) -> None:
        self.check_ready()
        self._update()

    def _update(self) -> None:
        try:
            self.view.update()
        except Exception:  # not on screen (yet / any more)
            pass

    # ---- form -----------------------------------------------------------------

    def raw_inputs(self) -> dict[str, Any]:
        return {name: fc.value for name, fc in self.fields.items()}

    def invalidate(self, e=None) -> None:
        """Inputs changed: keep a draft, and drop the result so a stale preview can never be committed."""
        self.app.drafts.save(self.plugin.id, self.raw_inputs())
        self._render_notes()
        self._update()
        self.generation += 1
        self.payload = None
        if self.has_output:
            self.has_output = False
            self.output.controls = []
            self.status.value = ""
            self.view.update()

    def _render_notes(self) -> None:
        try:
            settings = self.plugin.resolve_settings(self.app.job_settings(self.plugin.id))
            notes = self.plugin.field_notes(self.raw_inputs(), settings)
        except Exception:  # a broken note must not break the screen
            notes = {}
        for name, text in self.notes.items():
            text.value = notes.get(name, "")
            text.visible = bool(text.value)

    def _browse_file(self, fc: FieldControl) -> None:
        """Browse for a FILE(S) field with TaskDeck's own browser (real paths), starting where its (last) file
        is, else where another file field's file is (e.g. Supporting DLLs: the executable's folder)."""
        exts = tuple(e.lower() for e in fc.field.extensions)
        if fc.field.preview:  # a photo field: the photo grid, starting at the camera's photos (DCIM)
            PhotoPicker.pick(self.app, lambda paths, separate: fc.picked_many([str(p) for p in paths], separate),
                             title=f"Choose {fc.field.label}", noun=fc.field.grouped,
                             accept=(lambda name: name.lower().endswith(exts)) if exts else photos.is_image)
            return
        candidates = [line.strip() for line in str(fc.value or "").splitlines() if line.strip()][-1:] + \
            [str(other.value) for other in self.fields.values()
             if other is not fc and other.field.kind == FieldKind.FILE and other.value]
        folders = [Path(c).expanduser().parent for c in candidates]
        FileBrowser.pick_file(self.app, lambda path: fc.picked(str(path)),
                              start=next((f for f in folders if f.is_dir()), None),
                              title=f"Choose {fc.field.label}",
                              accept=(lambda name: name.lower().endswith(exts)) if exts else (lambda name: True),
                              kind=" or ".join(exts) + " files" if exts else "files")

    def _linked(self, text: str) -> list[ft.TextSpan]:
        """Text with every web address in it a tappable link (opens in the browser)."""
        spans: list[ft.TextSpan] = []
        at = 0
        for m in URL.finditer(text):
            if m.start() > at:
                spans.append(ft.TextSpan(text[at:m.start()]))
            url = m.group(0)
            spans.append(ft.TextSpan(url, style=ft.TextStyle(color=ft.Colors.PRIMARY, decoration=ft.TextDecoration.UNDERLINE),
                                     on_click=lambda e, url=url: self.app.open_url(url)))
            at = m.end()
        if at < len(text):
            spans.append(ft.TextSpan(text[at:]))
        return spans

    def _take_photos(self, fc: FieldControl) -> None:
        """Take photos (fields with Field.camera): TaskDeck's camera; the photos join the field in order."""
        CameraCapture.open(self.app, lambda paths: fc.picked_many([str(p) for p in paths]),
                           title=fc.field.label, guides=fc.field.camera)

    def clear(self, e=None) -> None:
        for fc in self.fields.values():
            fc.value = fc.field.default
        self.invalidate()
        self.app.drafts.clear(self.plugin.id)
        self.view.update()

    # ---- pipeline display ---------------------------------------------------------

    def _step_row(self, s, state: str = "", seconds: float | None = None) -> ft.Control:
        icon = {"ok": ft.Icons.CHECK_CIRCLE, "fail": ft.Icons.ERROR, "run": ft.Icons.PENDING}.get(state, ft.Icons.CIRCLE_OUTLINED)
        color = {"ok": ft.Colors.GREEN, "fail": ft.Colors.ERROR, "run": ft.Colors.PRIMARY}.get(state, ft.Colors.OUTLINE)
        timing = f"{seconds * 1000:.1f} ms" if seconds is not None else ""
        return ft.Row(
            [
                ft.Icon(icon, size=16, color=color),
                ft.Container(
                    ft.Text(s.stage.value, size=10, color=ft.Colors.WHITE),
                    bgcolor=STAGE_COLOR[s.stage],
                    border_radius=6,
                    padding=ft.Padding.symmetric(horizontal=6, vertical=1),
                ),
                ft.Text(s.name, size=13, expand=True),
                ft.Text(timing, size=11, color=ft.Colors.ON_SURFACE_VARIANT),
            ],
            spacing=8,
        )

    # ---- actions ------------------------------------------------------------------

    def toggle_pin(self, e=None) -> None:
        pinned = self.app.favorites.toggle(self.plugin.id)
        self.pin_button.selected = pinned
        self.pin_button.update()
        self.app.on_favorites_changed()
        self.app.toast("Pinned to Home" if pinned else "Unpinned")

    def cancel(self, e=None) -> None:
        if self.ctx:
            self.ctx.cancel()

    async def run(self, e=None) -> None:
        if self.run_button.disabled or self.blocked:
            return
        raw = self.raw_inputs()
        self.app.drafts.save(self.plugin.id, raw)
        if not await self._unlock_accounts(raw):
            return
        generation, task_before = self.generation, self.task
        self.ctx = Context({}, services={**self.app.services(), "start_task": self._start_task})
        self._set_running(True)
        steps = list(self.pipeline)
        at = {"i": 0, "total": len(steps), "name": ""}

        def on_progress(i: int, total: int, s) -> None:
            # Called from the worker thread; only touch plain attributes and schedule a redraw.
            at.update(i=i, total=total, name=s.name)
            self.progress.value = i / total if total else 1
            self.status.value = f"Step {min(i + 1, total)}/{total}: {s.name}" if i < total else "Done"
            self.steps_list.controls = [
                self._step_row(st, "ok" if j < i else "run" if j == i else "") for j, st in enumerate(steps)
            ]
            self.app.page.update()

        def on_status(text: str, fraction: float | None) -> None:
            # A step saying what it's doing (ctx.status): under the bar, and the bar moves within the step.
            i, total = at["i"], at["total"]
            if i < total:
                self.progress.value = (i + (fraction or 0)) / total
                self.status.value = f"Step {i + 1}/{total}: {at['name']}" + (f" · {text}" if text else "")
                self.app.page.update()

        self.ctx.on_status = on_status
        settings = self.app.job_settings(self.plugin.id)
        report = await asyncio.to_thread(self._traced(self._network_scoped(self.plugin.run, self.ctx), "parse"),
                                         raw, on_progress, self.ctx, settings)
        if generation != self.generation:  # inputs were edited while this was running
            self._set_running(False)
            self.status.value = "Input changed while running; run again."
            self.view.update()
            return
        # The run only started a background task: that has the screen from here, and goes into History itself.
        handed_over = report.ok and report.result is None and self.task is not None and self.task is not task_before
        if handed_over:
            self.status.value = ""
        else:
            self._show_report(report)
        self._set_running(False)
        if report.ok and not self.plugin.has_commit:
            # The draft is kept until the job is done (for jobs with a save step: until it saves).
            self.app.drafts.clear(self.plugin.id)
        if not handed_over:
            self.app.history.add(self.plugin.id, report.ok, _summary(report), self.plugin.history_inputs(raw))
            self.app.on_history_changed()
        self.view.update()

    # ---- background tasks ------------------------------------------------------------

    def _start_task(self, title: str, work, retry_label: str = "", inputs: dict[str, Any] | None = None) -> Task:
        """``Context.services["start_task"]``: run work(task) in the background under the job's Wi-Fi-only
        setting, shown on this screen (and in the notification) like Extract Archive. With ``retry_label``
        a failed or stopped task offers that button (e.g. "Retry upload"), which runs ``work`` again."""
        network, settings_id = getattr(self.app, "network", None), self.plugin.settings_id

        def run(t: Task) -> str:
            if network is None:
                return work(t)
            with network.scope(settings_id, lambda: t.cancel_requested, t.set_note):  # Wi-Fi only
                return work(t)

        inputs = dict(self.raw_inputs() if inputs is None else inputs)
        task = self.app.tasks.start(title, self.plugin.id, run, inputs=inputs)
        if retry_label:
            self._retries[task.id] = (title, work, retry_label)
        self.task = task
        self._render_task()  # the task may have finished already (and _on_task ran before the retry was known)
        return task

    def _resume(self, settings: dict[str, Any]) -> None:
        """Show what the job started earlier: live while it is still going, else how it went (worker thread, when
        the job opens)."""
        try:
            found = self.plugin.resume(settings)
        except Exception:  # a courtesy: running the job says what's wrong
            return
        if isinstance(found, Follow):
            self._follow(found)
        elif found and not (self.has_output or self.task or self.progress.visible):  # nothing newer on screen
            self._show_result(found)
            self._update()

    def _follow(self, follow: Follow) -> None:
        latest = self.app.tasks.latest(self.plugin.id)
        if latest and latest.running:  # already being shown
            return
        self.output.controls = []  # the preview is used up; the live card takes its place
        self.payload, self.has_output, self.status.value = None, False, ""
        self._start_task(follow.title, follow.work)
        self._render_readiness()
        self._update()

    def _on_task(self, task: Task) -> None:
        if task.job_id != self.plugin.id or (self.task and task is not self.task and self.task.running):
            return
        self.task = task
        if task.status == DONE and isinstance(task.result, Result) and self._shown_result is not task:
            self._shown_result = task
            self._show_result(task.result)
        self._render_task()
        self._render_readiness()
        self._update()

    def _render_task(self) -> None:
        t = self.task
        if not t or self._shown_result is t:  # its result is shown instead
            self.task_box.controls = []
        elif t.running:
            self.task_box.controls = task_view.running_rows(t, self.cancel_task)
        else:
            buttons: list[ft.Control] = [ft.TextButton("Close", on_click=self.dismiss_task)]
            retry = self._retries.get(t.id) if t.status in (FAILED, CANCELLED) else None
            if retry:
                buttons.insert(0, ft.FilledTonalButton(retry[2], icon=ft.Icons.REFRESH,
                                                       on_click=lambda e: self.app.page.run_task(self.retry_task, t)))
            if t.status == FAILED and t.fix == GOOGLE_ACCOUNT and hasattr(self.app, "google"):
                buttons.insert(0, ft.FilledButton("Connect again", icon=ft.Icons.LOGIN,
                                                  on_click=lambda e: self.connect_again(t)))
            if isinstance(t.result, DriveLocation):
                url = task_view.drive_url(t.result)
                buttons.insert(0, ft.FilledTonalButton("Open in Drive", icon=ft.Icons.OPEN_IN_NEW,
                                                       on_click=lambda e: self.app.open_url(url)))
            self.task_box.controls = [task_view.finished_card(t, buttons)]

    def cancel_task(self, e=None) -> None:
        task = self.task
        if not task or not task.running:
            return

        def stop(e=None):
            self.app.page.pop_dialog()
            self.app.tasks.cancel(task)

        self.app.page.show_dialog(ft.AlertDialog(
            title=ft.Text(f"Stop {task.title[:1].lower()}{task.title[1:]}?"),
            content=ft.Text("What's already done stays."),
            actions=[ft.TextButton("Keep going", on_click=lambda e: self.app.page.pop_dialog()),
                     ft.FilledButton("Stop", on_click=stop)]))

    async def retry_task(self, t: Task) -> None:
        """Run a failed or stopped task's work again (e.g. upload the folder already on the phone), after
        unlocking the accounts it signs in with."""
        retry = self._retries.get(t.id)
        if not retry or (self.task and self.task.running):
            return
        if not await self._unlock_accounts(t.inputs):
            return
        title, work, label = retry
        self.app.tasks.forget(t)
        self._retries.pop(t.id, None)
        self._start_task(title, work, label, inputs=t.inputs)
        self._render_readiness()
        self._update()

    def connect_again(self, t: Task) -> None:
        """Google refused the saved sign-in: connect again, then retry the task (if it can be retried)."""
        def connected() -> None:
            if t.id in self._retries:
                self.app.page.run_task(self.retry_task, t)

        self.app.google.connect(on_done=connected)

    def dismiss_task(self, e=None) -> None:
        if self.task and not self.task.running:
            self.app.tasks.forget(self.task)
            self.task = None
        self._render_task()
        self._update()

    async def _unlock_accounts(self, raw: dict[str, Any]) -> bool:
        """Ask for the fingerprint when the run signs in with an account whose credentials are locked
        (e.g. Parse executable with "Push to Google Drive" on). False if they stay locked."""
        vault = getattr(self.app, "vault", None)
        if not vault or not any(vault.needs_unlock(a) for a in self.plugin.accounts_needed(raw)):
            return True
        if await self.app.unlock():
            return True
        self.status.value = "Your credentials are still locked: unlock them to sign in to your account."
        self._update()
        return False

    def _traced(self, fn, what: str):
        """fn, with a diagnostics trace of its own (in the worker thread): its steps, every network request,
        each AI model tried and why one failed, and how it ended. Copied to Google Drive like the tasks'.
        The user's inputs are not recorded."""
        def run(*args):
            try:
                trace = run_trace(getattr(self.app, "run_traces", None), self.plugin.id, what,
                                  getattr(self.plugin, "title", self.plugin.id))
            except Exception:  # diagnostics never stop the job
                trace = None
            if trace is None:
                return fn(*args)
            result, error = None, ""
            try:
                with http.scope(trace=trace):
                    result = fn(*args)
                return result
            except Exception:
                error = traceback.format_exc()
                raise
            finally:
                try:
                    _end_trace(trace, result, error)
                    diagnostics = getattr(self.app, "diagnostics", None)
                    if diagnostics:
                        diagnostics.sync_soon()
                except Exception:  # diagnostics never change how the job ended
                    pass
        return run

    def _network_scoped(self, fn, ctx):
        """fn, run under the job's Wi-Fi-only setting (in the worker thread): network requests wait for Wi-Fi,
        with "Waiting for Wi-Fi…" in the status line, and Cancel stops the wait."""
        network = getattr(self.app, "network", None)
        if network is None:
            return fn

        def on_wait(text: str) -> None:
            self.status.value = text or "Continuing…"
            self.app.page.update()

        def run(*args):
            cancelled = (lambda: ctx._cancelled) if ctx else (lambda: False)
            with network.scope(self.plugin.settings_id, cancelled, on_wait):
                return fn(*args)
        return run

    def _set_running(self, running: bool) -> None:
        self.run_button.disabled = running or self.blocked
        self.cancel_button.visible = running
        self.progress.visible = running
        self.progress.value = 0 if running else None
        if running:
            self.output.controls = []
            self.payload = None
        self.view.update()

    def _show_report(self, report: RunReport) -> None:
        rows = []
        for j, s in enumerate(self.pipeline):
            r = report.steps[j] if j < len(report.steps) else None
            rows.append(self._step_row(s, "" if r is None else "ok" if r.ok else "fail", r.seconds if r else None))
        self.steps_list.controls = rows
        self.has_output = True
        self.status.value = f"Finished in {report.seconds * 1000:.1f} ms" if report.ok else ""
        if not report.ok:
            self.output.controls = [_error_card(report.error or "Failed")]
            return
        result = report.result
        if result is None:
            self.output.controls = [ft.Text("Done (no output).")]
            return
        self._show_result(result)

    def _show_result(self, result: Result) -> None:
        """A run's result: its text, and the commit button when there is something to save."""
        self.has_output = True
        # Inputs the run worked out (each bank export in its account's row): into the form and the draft. Set
        # directly, not as an edit, so the preview stays good to save.
        worked_out = {k: v for k, v in (getattr(result, "inputs", None) or {}).items() if k in self.fields}
        for name, value in worked_out.items():
            self.fields[name].value = value
        if worked_out:
            self.app.drafts.save(self.plugin.id, self.raw_inputs())
            self._render_notes()
        parts: list[ft.Control] = []
        if result.title:
            parts.append(ft.Text(result.title, weight=ft.FontWeight.W_600))
        images = thumbnails.strip(result.images) if result.images else None
        if images:
            parts.append(images)
        if result.rows:
            parts.append(
                ft.Column(
                    [
                        ft.Row(
                            [
                                ft.Text(k, color=ft.Colors.ON_SURFACE_VARIANT, width=150),
                                ft.Text(spans=self._linked(v), selectable=True, expand=True,
                                        weight=ft.FontWeight.W_500),
                            ],
                            vertical_alignment=ft.CrossAxisAlignment.START,
                        )
                        for k, v in result.rows
                    ],
                    spacing=6,
                )
            )
        if result.table:
            if result.table_title:
                parts.append(ft.Text(result.table_title, weight=ft.FontWeight.W_600))
            parts.append(ft.Column(
                [ft.Row([ft.Text(k, selectable=True, expand=True),
                         ft.Text(v, selectable=True, text_align=ft.TextAlign.RIGHT, weight=ft.FontWeight.W_500)],
                        vertical_alignment=ft.CrossAxisAlignment.START)
                 for k, v in result.table],
                spacing=4))
        if result.text is not None:
            parts.append(ft.Text(spans=self._linked(result.text), selectable=True, font_family="monospace"))
        if result.warning:
            parts.append(ft.Text(result.warning, color=ft.Colors.ERROR))
        text = result.as_plain_text()
        parts.append(
            ft.Row(
                [ft.TextButton("Copy", icon=ft.Icons.COPY, on_click=lambda e: self.app.copy(text))],
                alignment=ft.MainAxisAlignment.END,
            )
        )
        self.output.controls = [ft.Card(ft.Container(ft.Column(parts, spacing=8), padding=16), variant=ft.CardVariant.OUTLINED)]
        if self.plugin.has_commit and result.payload is not None:
            self.payload = result.payload
            self.commit_button = ft.FilledButton(self.plugin.commit_label, icon=ft.Icons.SAVE_OUTLINED,
                                                 on_click=self.commit, height=52)
            self.commit_error = ft.Column()
            self.output.controls += [self.commit_button, self.commit_error]

    async def commit(self, e=None, payload: Any = None) -> None:
        """The only step with side effects. Disabled while running and after success.

        ``payload`` overrides the preview's when the user confirms a follow-up (e.g. "Replace row 44")."""
        if self.payload is None or (self.commit_button.disabled and payload is None):
            return
        payload, generation = payload if payload is not None else self.payload, self.generation
        self.commit_button.disabled = True
        self.commit_button.content = "Saving…"
        self.commit_error.controls = []
        self.view.update()
        outcome = await asyncio.to_thread(self._traced(self._network_scoped(self.plugin.attempt_commit, None),
                                                       "save"), payload, self.app.job_settings(self.plugin.id))
        ok, message = outcome.ok, outcome.message
        if ok:
            self.commit_button.content = self.plugin.committed_label
            self.commit_button.icon = ft.Icons.CHECK
            if generation == self.generation:
                self.app.drafts.clear(self.plugin.id)
            self.app.history.add(self.plugin.id, True, message, self.plugin.history_inputs(self.raw_inputs()))
            self.app.on_history_changed()
            self.app.toast(message)
            if outcome.follow:
                self._follow(outcome.follow)
            after = getattr(self.plugin, "after_commit_job", "")
            following = self.app.registry.get(after) if after else None
            if following:
                self.commit_error.controls = [ft.FilledTonalButton(
                    following.title, icon=plugin_icon(following), height=52,
                    on_click=lambda e, j=following.id: self.app.open_job(j, run=True))]
            if self.plugin.clear_after_commit and generation == self.generation:
                self.clear()  # ready for the next entry
                self.status.value = message
                self.view.update()
                return
        else:
            self.commit_button.content = self.plugin.commit_label
            # Re-enable only if the preview is still current.
            self.commit_button.disabled = generation != self.generation
            self.commit_error.controls = [_error_card(message)]
            if outcome.confirm and generation == self.generation:
                confirm = outcome.confirm
                self.commit_error.controls.append(ft.OutlinedButton(
                    confirm.confirm_label, icon=ft.Icons.WARNING_AMBER,
                    on_click=lambda e: self.app.page.run_task(self.commit, None, confirm.payload)))
        self.view.update()


def _end_trace(trace: Any, result: Any, error: str) -> None:
    """A job run's steps and how it ended (a RunReport from Parse, a CommitOutcome from Save)."""
    for s in getattr(result, "steps", None) or []:
        trace("step", name=s.name, ok=s.ok, secs=round(s.seconds, 2), **({"error": s.error} if s.error else {}))
    ok = getattr(result, "ok", False)
    message = getattr(result, "error", None) or getattr(result, "message", "") or ""
    status = "cancelled" if getattr(result, "cancelled", False) else "done" if ok else "failed"
    trace("end", status=status, message=message, secs=round(trace.clock() - trace.started, 1),
          **({"traceback": error} if error else {}))
    trace.close()


def _error_card(message: str) -> ft.Control:
    return ft.Container(
        ft.Row([ft.Icon(ft.Icons.ERROR_OUTLINE, color=ft.Colors.ON_ERROR_CONTAINER),
                ft.Text(message, color=ft.Colors.ON_ERROR_CONTAINER, expand=True, selectable=True)]),
        bgcolor=ft.Colors.ERROR_CONTAINER,
        border_radius=12,
        padding=12,
    )


def _summary(report: RunReport) -> str:
    if not report.ok:
        return report.error or "Failed"
    if report.result is None:
        return "Done"
    return report.result.as_plain_text().splitlines()[0] if report.result.as_plain_text() else "Done"


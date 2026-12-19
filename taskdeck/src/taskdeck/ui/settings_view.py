"""Per-job settings screen, generated from the plugin's ``settings`` fields."""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

import flet as ft

from taskdeck.core import JobPlugin, SettingsCheck, SettingsResult, check_settings

from .common import icon_for, screen_view
from .forms import FieldControl

if TYPE_CHECKING:
    from .app import TaskDeckApp


class JobSettingsScreen:
    def __init__(self, app: "TaskDeckApp", plugin: JobPlugin):
        self.app = app
        self.plugin = plugin
        values = plugin.resolve_settings(app.job_settings(plugin.id))
        self.saved_keys = {f.name: str(values.get(f.name) or "") for f in plugin.settings if f.credential}
        self.fields = {f.name: FieldControl(self._shared_help(f), values.get(f.name)) for f in plugin.settings}
        # What Test settings / Save found: what works, what doesn't and why.
        self.report = ft.Column(spacing=6)
        self.test_button = ft.OutlinedButton("Test settings", icon=ft.Icons.FACT_CHECK_OUTLINED, height=48,
                                             on_click=self.test)
        self.view = screen_view(
            route=f"/job/{plugin.id}/settings",
            # Save is also in the top bar so it is reachable without scrolling past the form.
            appbar=ft.AppBar(
                title=ft.Text(f"Settings · {plugin.title}", max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                actions=[ft.TextButton("Save", icon=ft.Icons.CHECK, on_click=self.save)],
            ),
            spacing=16,
            controls=[
                ft.Text("Stored only on this device. A key is stored once and shared by every job that uses it.",
                        color=ft.Colors.ON_SURFACE_VARIANT),
                *self._conflict_notes(),
                *[fc.control for fc in self.fields.values()],
                *self._actions(),
                self.test_button,
                self.report,
                ft.Row(
                    [
                        ft.FilledButton("Save", icon=ft.Icons.SAVE_OUTLINED, on_click=self.save, height=52),
                        ft.TextButton("Reset to defaults", on_click=self.reset, height=52),
                    ]
                ),
            ],
        )

    def _others(self, field) -> list[str]:
        """Titles of the other jobs that use this setting's credential."""
        if not field.credential or not getattr(self.app, "vault", None):
            return []
        vault, sid = self.app.vault, self.plugin.settings_id
        titles = []
        for other in vault.users(vault.credential(sid, field.name)):
            if other != sid:
                p = self.app.registry.get(other)
                titles.append(p.title if p else other)
        return titles

    def _shared_help(self, field):
        others = self._others(field)
        if not others:
            return field
        note = f"Shared with {', '.join(others)}: changing it here changes it there too."
        return dataclasses.replace(field, help=f"{field.help} {note}".strip())

    def _conflict_notes(self) -> list[ft.Control]:
        if not any(f.credential for f in self.plugin.settings) or not getattr(self.app, "vault", None):
            return []
        vault, sid, out = self.app.vault, self.plugin.settings_id, []
        for f in self.plugin.settings:
            name = vault.credential(sid, f.name) if f.credential else ""
            if name in vault.conflicts:
                titles = [self.app.registry.get(s).title if self.app.registry.get(s) else s for s in vault.conflicts[name]]
                out.append(ft.Text(f"{f.label}: {', '.join(titles)} have different ones. Each keeps its own until you "
                                   "save one here, which then becomes the one they all use.", color=ft.Colors.ERROR))
        return out

    def current_values(self) -> dict:
        return {name: (fc.value.strip() if isinstance(fc.value, str) else fc.value) for name, fc in self.fields.items()}

    def _actions(self) -> list[ft.Control]:
        out: list[ft.Control] = []
        for action in self.plugin.settings_actions:
            result = ft.Text("", selectable=True, size=13)
            button = ft.OutlinedButton(action.label, icon=icon_for(action.icon), height=48)
            button.on_click = lambda e, a=action, r=result, b=button: self._run_action(a, r, b)
            out.append(ft.Column([button, result], spacing=6, horizontal_alignment=ft.CrossAxisAlignment.START))
        return out

    def _run_action(self, action, result: ft.Text, button: ft.Control) -> None:
        values = self.plugin.resolve_settings(self.current_values())
        button.disabled = True
        result.value = "Working…"
        self.view.update()

        def work():
            try:
                found = action.run(values)
                if isinstance(found, SettingsResult):
                    for name, value in found.values.items():
                        if name in self.fields:
                            self.fields[name].value = value
                    found = found.text
                result.value = found
            except Exception as exc:  # a broken check must not break the screen
                result.value = f"{type(exc).__name__}: {exc}"
            button.disabled = False
            self.view.update()

        self.app.page.run_thread(work)

    def test(self, e=None) -> None:
        """Check the settings as entered, without saving: what works, what doesn't and why."""
        self._check(then_save=False)

    def save(self, e=None) -> None:
        """Check first. Settings that pass are saved; ones that don't are only saved after "Save anyway",
        so working settings aren't replaced by broken ones by accident."""
        self._check(then_save=True)

    def save_anyway(self, e=None) -> None:
        self._store(self.plugin.clean_settings(self.current_values()), "Settings saved (not working yet)")

    def _store(self, values: dict, message: str) -> None:
        cleared = [f for f in self.plugin.settings
                   if f.credential and self.saved_keys.get(f.name) and not str(values.get(f.name) or "").strip()]
        if cleared:
            self._ask_remove(cleared, values, message)
            return
        self._save(values, message)

    def _ask_remove(self, cleared, values: dict, message: str) -> None:
        """A blank key field keeps the saved key; removing one is asked for, since other jobs may use it."""
        vault, sid = self.app.vault, self.plugin.settings_id
        lines = []
        for f in cleared:
            others = self._others(f)
            lines.append(f"• {f.label}" + (f" (also used by {', '.join(others)})" if others else ""))

        def keep(e=None):
            self.app.page.pop_dialog()
            self._save(values, message)

        def remove(e=None):
            self.app.page.pop_dialog()
            for f in cleared:
                self.app.remove_credential(vault.credential(sid, f.name))
            self._save(values, message)

        self.app.page.show_dialog(ft.AlertDialog(
            title=ft.Text("Remove the saved key?"),
            content=ft.Text("You emptied:\n" + "\n".join(lines) + "\n\nKeep it, or remove it from this device?"),
            actions=[ft.TextButton("Remove", on_click=remove), ft.FilledButton("Keep it", on_click=keep)],
        ))

    def _save(self, values: dict, message: str) -> None:
        self.app.save_job_settings(self.plugin.id, values)
        self.app.toast(message)
        self.app.back()

    def _check(self, then_save: bool) -> None:
        self.test_button.disabled = True
        self.report.controls = [ft.Row([ft.ProgressRing(width=16, height=16, stroke_width=2),
                                        ft.Text("Checking the settings…", size=13)])]
        self.view.update()

        def work():
            try:
                result = check_settings(self.plugin, self.current_values())
            except Exception as exc:  # a broken check must not break the screen
                result = None
                self.report.controls = [ft.Text(f"Couldn't check: {type(exc).__name__}: {exc}", selectable=True)]
            self.test_button.disabled = False
            if result is not None:
                for name, value in result.fixes.items():  # fixes the checks found: show them in the form
                    if name in self.fields:
                        self.fields[name].value = value
                if then_save and result.ok:
                    self._store({n: result.settings.get(n) for n in self.fields}, "Settings saved and checked")
                    return
                self._render_report(result, then_save)
            self.view.update()

        self.app.page.run_thread(work)

    def _render_report(self, result: SettingsCheck, after_save: bool) -> None:
        lines = [ft.Text(f"✓ {m}", color=ft.Colors.PRIMARY, selectable=True) for m in result.passed]
        for p in result.problems:
            lines.append(ft.Text(f"{'✗' if p.blocking else '•'} {p.message}", selectable=True,
                                 color=ft.Colors.ERROR if p.blocking else ft.Colors.ON_SURFACE))
        if result.ok:
            lines.insert(0, ft.Text("Everything checked out." + (" Tap Save to keep these settings."
                                                                 if result.fixes else ""), weight=ft.FontWeight.W_600))
        else:
            lines.insert(0, ft.Text("These settings don't work yet:" + (" nothing was saved, your saved settings"
                                                                         " are unchanged." if after_save else ""),
                                    weight=ft.FontWeight.W_600, color=ft.Colors.ERROR))
            if after_save:
                lines.append(ft.TextButton("Save anyway", icon=ft.Icons.SAVE_AS_OUTLINED, on_click=self.save_anyway))
        self.report.controls = lines

    def reset(self, e=None) -> None:
        for fc in self.fields.values():
            if not fc.field.secret:  # never clears a key
                fc.value = fc.field.default
        self.view.update()

"""TaskDeck needs Android's "All files access": without it, Android hides the files other apps saved (a PDF
downloaded in the browser, an archive in Download) from every job's Browse, and nothing can be written outside
TaskDeck's own folder. So the app checks it at startup and whenever it comes back to the front, and until it is
on, this screen covers the app with one thing to do: allow it.

On a desktop there is nothing to ask for, and the screen never shows. On an APK too old to ask (no permission
plugin), it says to install the new one, and can be passed for this session.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import flet as ft

from . import file_access

if TYPE_CHECKING:
    from .app import TaskDeckApp

ROUTE = "/file-access"
WHY = ("Without it, Android hides the files other apps saved, like the PDFs your browser downloads, from TaskDeck, "
       "so Browse shows empty folders, and jobs can't save anything outside TaskDeck's own folder.")
WHERE = "You can also turn it on in Settings › Apps › Special app access › All files access › TaskDeck."


class FileAccessGate:
    def __init__(self, app: "TaskDeckApp"):
        self.app = app
        self.passed = False  # "Continue without" on an APK that can't ask (this session only)
        self.note = ft.Text("", color=ft.Colors.ERROR, visible=False)
        self.view = ft.View(route=ROUTE, controls=[ft.SafeArea(self._content(), expand=True)], padding=24)

    @property
    def shown(self) -> bool:
        return self.view in self.app.page.views

    def _content(self) -> ft.Control:
        if not file_access.supported():
            actions = [ft.Text(file_access.NEEDS_APK),
                       ft.TextButton("Continue without file access", on_click=lambda e: self._pass())]
        else:
            actions = [ft.FilledButton("Allow file access", icon=ft.Icons.FOLDER_SHARED, height=48,
                                       on_click=lambda e: self.app.page.run_task(self.allow)),
                       ft.TextButton("Check again", icon=ft.Icons.REFRESH,
                                     on_click=lambda e: self.app.page.run_task(self.check))]
        return ft.Column([
            ft.Icon(ft.Icons.FOLDER_SHARED, size=56, color=ft.Colors.PRIMARY),
            ft.Text("TaskDeck needs access to your files", size=22, weight=ft.FontWeight.W_600),
            ft.Text(WHY),
            ft.Text("Android will show a switch: “Allow access to manage all files”. Turn it on, then come back."),
            *actions,
            self.note,
            ft.Text(WHERE, size=12, color=ft.Colors.ON_SURFACE_VARIANT),
        ], spacing=14, horizontal_alignment=ft.CrossAxisAlignment.START, scroll=ft.ScrollMode.AUTO)

    async def check(self) -> bool:
        """Show or remove the screen as the permission is now. -> whether TaskDeck has access."""
        ok = self.passed or await file_access.granted()
        if ok:
            self._hide()
        else:
            self._show()
        return ok

    async def allow(self) -> None:
        """Open Android's switch for TaskDeck; when the user comes back, check again."""
        await file_access.request()
        if not await self.check():
            self.note.value = "File access is still off. Turn on “Allow access to manage all files” for TaskDeck."
            self.note.visible = True
            self.app.page.update()

    def _pass(self) -> None:
        self.passed = True
        self._hide()

    def _show(self) -> None:
        if not self.shown:
            self.note.visible = False
            self.app.page.views.append(self.view)
            self.app.page.update()

    def _hide(self) -> None:
        if self.shown:
            self.app.page.views.remove(self.view)
            self.app.page.update()

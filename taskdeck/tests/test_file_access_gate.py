"""The startup screen that requires Android's "All files access" (ui/file_access_gate.py)."""

import asyncio
import inspect
import types

import flet as ft
import pytest

from taskdeck.core import JsonStore
from taskdeck.ui import file_access


class FakePage:
    def __init__(self):
        self.views, self.web, self.platform, self.overlay = [], False, None, []

    def update(self, *a):
        pass

    def run_task(self, fn, *args):
        result = fn(*args)
        if inspect.isawaitable(result):
            asyncio.run(result)

    def show_dialog(self, d):
        pass


@pytest.fixture
def phone(monkeypatch):
    """Android's permission as a switch the test flips; request() turns it on when ``allow_on_request``."""
    state = {"granted": False, "supported": True, "allow_on_request": True, "requests": 0}

    async def granted():
        return state["granted"]

    async def request():
        state["requests"] += 1
        state["granted"] = state["granted"] or state["allow_on_request"]
        return state["granted"]

    monkeypatch.setattr(file_access, "granted", granted)
    monkeypatch.setattr(file_access, "request", request)
    monkeypatch.setattr(file_access, "supported", lambda: state["supported"])
    return state


def make_app(tmp_path):
    from taskdeck.ui.app import TaskDeckApp
    app = TaskDeckApp(FakePage(), store=JsonStore(tmp_path / "state.json"), vault_backend=None)
    app.toast = lambda *a: None
    return app


def resume(app):
    app.on_lifecycle(types.SimpleNamespace(state=ft.AppLifecycleState.RESUME))


def test_without_access_the_app_is_covered_until_it_is_allowed(tmp_path, phone):
    app = make_app(tmp_path)
    assert app.file_gate.shown and app.page.views[-1] is app.file_gate.view
    app.back()
    app.on_view_pop(None)
    assert app.file_gate.shown                                  # Back doesn't leave it
    asyncio.run(app.file_gate.allow())
    assert phone["requests"] == 1 and not app.file_gate.shown
    assert app.page.views == [app.root]


def test_still_off_after_asking_says_so(tmp_path, phone):
    phone["allow_on_request"] = False
    app = make_app(tmp_path)
    asyncio.run(app.file_gate.allow())
    assert app.file_gate.shown and app.file_gate.note.visible and "still off" in app.file_gate.note.value


def test_turned_on_or_off_in_settings_is_noticed_on_return(tmp_path, phone):
    phone["granted"] = True
    app = make_app(tmp_path)
    assert not app.file_gate.shown
    phone["granted"] = False                                    # revoked in Android's settings
    resume(app)
    assert app.file_gate.shown
    phone["granted"] = True                                     # turned on in Android's settings
    resume(app)
    assert not app.file_gate.shown


def test_a_job_opened_meanwhile_stays_under_it(tmp_path, phone):
    app = make_app(tmp_path)
    app.open_job("tip_split")
    assert app.page.views[-1] is app.file_gate.view and app.page.views[-2] is app.top_job_screen.view
    asyncio.run(app.file_gate.allow())
    assert app.page.views[-1] is app.top_job_screen.view


def test_an_apk_too_old_to_ask_can_be_passed(tmp_path, phone):
    phone["supported"] = False
    app = make_app(tmp_path)
    assert app.file_gate.shown
    app.file_gate._pass()
    assert not app.file_gate.shown
    resume(app)
    assert not app.file_gate.shown                              # passed for this session


def test_on_a_desktop_there_is_nothing_to_ask(tmp_path):
    app = make_app(tmp_path)                                    # the real file_access: not Android
    assert not app.file_gate.shown

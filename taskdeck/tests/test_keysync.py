"""Syncing shared credentials with the keys service (core/keysync.py), against a fake workstation that
behaves like taskdeck-keys/keys_service: revisions, 409 on a stale base, removals kept."""

import asyncio

import pytest
from test_vault import FakeKeystore

from taskdeck.core import JsonStore, Vault
from taskdeck.core.keysync import STATE, KeysUnavailable, KeySync
from taskdeck.core.secrets import ENABLED

FIELDS = {
    "daily_log": {"service_account_json": "google_service_account", "fallback_api_key": "gemini_api_key"},
    "budget": {"service_account_json": "google_service_account"},
    "keys": {"token"},
}
CODE = "K7QM3XPD"


class Workstation:
    def __init__(self):
        self.items: dict[str, dict] = {}
        self.rev = 0
        self.tokens = set()
        self.up = True
        self.calls = []

    def set(self, name, value):
        self.rev += 1
        self.items[name] = {"value": value, "rev": self.rev}

    def __call__(self, method, url, body, headers):
        if not self.up:
            raise OSError("connection refused")
        path = url.split(".net", 1)[1]
        self.calls.append((method, path))
        if path == "/api/pair":
            if body["code"] != CODE:
                return 401, {"error": "That code is wrong or expired."}
            self.tokens.add("T0K-secret")
            return 200, {"device": "d1", "token": "T0K-secret"}
        if headers.get("Authorization") != "Bearer T0K-secret" or "T0K-secret" not in self.tokens:
            return 401, {"error": "not connected"}
        if path == "/api/sync":
            return 200, {"rev": self.rev, "credential": dict(self.items), "settings": {}}
        name, _, query = path.removeprefix("/api/credential/").partition("?")
        value = body["value"] if method == "PUT" else None
        base = body.get("base") if method == "PUT" else (int(query.split("=")[1]) if query else None)
        current = self.items.get(name)
        if (current or {}).get("value") == value:
            return 200, current or {"value": None, "rev": 0}
        if base is not None and (current["rev"] if current else 0) != base:
            return 409, {"error": "changed", "current": current or {"value": None, "rev": 0}}
        self.set(name, value)
        return 200, self.items[name]


def run(coro):
    return asyncio.run(coro)


def device(tmp_path, name="phone", vault=False):
    store = JsonStore(tmp_path / f"{name}.json")
    backend = None
    if vault:
        backend = FakeKeystore()
        store.set(ENABLED, True)
    v = Vault(backend, store, FIELDS)
    if vault:
        run(v.unlock())
    return v, store


def connected(tmp_path, ws, name="phone", vault=False):
    v, store = device(tmp_path, name, vault)
    sync = KeySync(v, store, ws)
    ops = sync.connect("https://keys.example.ts.net", CODE, name)
    if ops:
        run(v.persist(ops))
    return v, store, sync


def test_a_key_entered_on_one_device_reaches_the_other(tmp_path):
    ws = Workstation()
    phone, _, phone_sync = connected(tmp_path, ws, "phone")
    desk, _, desk_sync = connected(tmp_path, ws, "desk")
    phone.stage("daily_log", {"fallback_api_key": "AIzaONE"})
    assert phone_sync.pending() == ["gemini_api_key"]
    assert phone_sync.sync().pushed == ["gemini_api_key"]
    assert phone_sync.pending() == []
    assert desk_sync.sync().pulled == ["gemini_api_key"]
    assert desk.secrets_for("daily_log") == {"fallback_api_key": "AIzaONE"}


def test_a_device_that_lost_its_keys_gets_them_back_and_never_erases_the_workstation(tmp_path):
    ws = Workstation()
    ws.set("google_service_account", "{key}")
    phone, _, sync = connected(tmp_path, ws, vault=True)
    run(phone.persist(sync.sync().ops))
    assert phone.secrets_for("budget") == {"service_account_json": "{key}"}
    phone.backend.data.clear()  # Android erased the vault, the device token with it
    phone.lock()
    run(phone.unlock())
    assert phone.named() == {}
    with pytest.raises(KeysUnavailable, match="Connect it again"):
        sync.sync()
    run(phone.persist(sync.connect(sync.url, CODE, "phone")))  # connect again: a new code
    result = sync.sync()
    run(phone.persist(result.ops))
    assert result.pulled == ["google_service_account"] and not result.pushed
    assert ws.items["google_service_account"]["value"] == "{key}"
    assert phone.backend.data["credential:google_service_account"] == "{key}"


def test_changed_on_both_sides_is_a_conflict_until_chosen(tmp_path):
    ws = Workstation()
    phone, _, phone_sync = connected(tmp_path, ws, "phone")
    desk, _, desk_sync = connected(tmp_path, ws, "desk")
    phone.stage("daily_log", {"fallback_api_key": "AIzaONE"})
    phone_sync.sync()
    desk_sync.sync()
    phone.stage("daily_log", {"fallback_api_key": "AIzaPHONE"})
    desk.stage("daily_log", {"fallback_api_key": "AIzaDESK"})
    desk_sync.sync()
    result = phone_sync.sync()
    assert result.conflicts == ["gemini_api_key"]
    assert phone.named()["gemini_api_key"] == "AIzaPHONE"  # neither side overwritten
    assert ws.items["gemini_api_key"]["value"] == "AIzaDESK"
    assert phone_sync.pending() == []  # a conflict isn't "pending": it waits for the choice
    phone_sync.resolve("gemini_api_key", keep_here=True)
    assert ws.items["gemini_api_key"]["value"] == "AIzaPHONE"
    assert desk_sync.sync().pulled == ["gemini_api_key"]
    assert desk.named()["gemini_api_key"] == "AIzaPHONE"


def test_take_the_workstations_value(tmp_path):
    ws = Workstation()
    ws.set("gemini_api_key", "AIzaWS")
    phone, _, sync = connected(tmp_path, ws)
    phone.stage("daily_log", {"fallback_api_key": "AIzaHERE"})
    assert sync.sync().conflicts == ["gemini_api_key"]  # first connect, both have one: ask
    sync.resolve("gemini_api_key", keep_here=False)
    assert phone.named()["gemini_api_key"] == "AIzaWS"
    assert sync.pending() == [] and sync.sync().pushed == []


def test_removal_is_explicit_and_reaches_the_workstation(tmp_path):
    ws = Workstation()
    phone, _, phone_sync = connected(tmp_path, ws, "phone")
    desk, _, desk_sync = connected(tmp_path, ws, "desk")
    phone.stage("daily_log", {"fallback_api_key": "AIzaONE"})
    phone_sync.sync()
    desk_sync.sync()
    phone.remove("gemini_api_key")
    phone_sync.note_removed("gemini_api_key")
    assert phone_sync.pending() == ["gemini_api_key"]
    assert phone_sync.sync().pushed == ["gemini_api_key"]
    assert ws.items["gemini_api_key"]["value"] is None
    assert desk_sync.sync().pulled == ["gemini_api_key"]
    assert "gemini_api_key" not in desk.named()


def test_workstation_off_keeps_working_locally(tmp_path):
    ws = Workstation()
    phone, _, sync = connected(tmp_path, ws)
    ws.up = False
    phone.stage("daily_log", {"fallback_api_key": "AIzaONE"})
    with pytest.raises(KeysUnavailable):
        sync.sync()
    assert phone.secrets_for("daily_log") == {"fallback_api_key": "AIzaONE"}
    assert sync.pending() == ["gemini_api_key"]
    ws.up = True
    assert sync.sync().pushed == ["gemini_api_key"]


def test_wrong_code_and_revoked_device(tmp_path):
    ws = Workstation()
    v, store = device(tmp_path)
    sync = KeySync(v, store, ws)
    with pytest.raises(KeysUnavailable, match="wrong or expired"):
        sync.connect("https://keys.example.ts.net", "NOPE", "phone")
    assert not sync.connected
    sync.connect("https://keys.example.ts.net", CODE, "phone")
    ws.tokens.clear()
    with pytest.raises(KeysUnavailable, match="not connected"):
        sync.sync()


def test_the_token_is_a_secret_and_values_are_not_in_the_sync_state(tmp_path):
    ws = Workstation()
    phone, store, sync = connected(tmp_path, ws, vault=True)
    assert phone.backend.data["settings:keys:token"] == "T0K-secret"
    assert "T0K-secret" not in (tmp_path / "phone.json").read_text()
    phone.stage("daily_log", {"fallback_api_key": "AIzaSECRET"})
    sync.sync()
    assert "AIzaSECRET" not in str(store.get(STATE))


def test_locked_vault_skips(tmp_path):
    ws = Workstation()
    phone, _, sync = connected(tmp_path, ws, vault=True)
    phone.lock()
    ws.calls.clear()
    assert sync.sync().pushed == [] and ws.calls == []


def test_disconnect_forgets_the_token_but_keeps_the_keys(tmp_path):
    ws = Workstation()
    phone, _, sync = connected(tmp_path, ws)
    phone.stage("daily_log", {"fallback_api_key": "AIzaONE"})
    sync.disconnect()
    assert not sync.connected and sync.token() == ""
    assert phone.named() == {"gemini_api_key": "AIzaONE"}


# ---- in the app -----------------------------------------------------------------------------------------

def test_app_syncs_a_saved_key_and_shows_a_conflict(tmp_path):
    from test_vault import FakePage

    from taskdeck.ui.app import TaskDeckApp

    class Page(FakePage):
        def run_thread(self, fn, *args):
            fn(*args)

        def pop_dialog(self):
            pass

    ws = Workstation()
    store = JsonStore(tmp_path / "state.json")
    app = TaskDeckApp(Page(), store=store, vault_backend=None)
    app.toasts = []
    app.toast = app.toasts.append
    app.keys.transport = ws
    run(app.vault.persist(app.keys.connect("https://keys.example.ts.net", CODE, "phone")))
    app.save_job_settings("daily_log", {"sheet_id": "S", "fallback_api_key": "AIzaONE"})
    assert ws.items["gemini_api_key"]["value"] == "AIzaONE"
    ws.set("gemini_api_key", "AIzaELSEWHERE")
    app.save_job_settings("daily_log", {"sheet_id": "S", "fallback_api_key": "AIzaTWO"})
    assert "choose which to keep" in app.toasts[-1]
    app.go("settings")
    texts = [c.value for c in app.workstation_rows() if hasattr(c, "value") and isinstance(c.value, str)]
    assert any("Which one should both keep?" in t for t in texts)
    app.resolve_key("gemini_api_key", keep_here=True)
    assert ws.items["gemini_api_key"]["value"] == "AIzaTWO" and not app.keys.conflicts

"""Named credentials: one stored copy per key, shared by the jobs that use it, never lost to a rename,
a blank field, or two jobs disagreeing (core/credentials.py, core/secrets.py)."""

import asyncio

import pytest
from test_vault import FakeKeystore

from taskdeck.core import JsonStore, PluginRegistry, Vault, credentials
from taskdeck.core.secrets import ENABLED, PLAIN

FIELDS = {
    "daily_log": {"service_account_json": "google_service_account", "fallback_api_key": "gemini_api_key"},
    "budget": {"service_account_json": "google_service_account"},
    "account:google": {"refresh_token"},  # an account's token: kept per job, as before
}

# Every name ever shipped. Stored keys are found by these names on the user's devices: a name may only leave
# CREDENTIALS by moving to RETIRED (with its replacement). Add new names here when you add them there.
EVER_SHIPPED = {"google_service_account", "gemini_api_key", "ai_workstation_llm_key", "home_runner_key",
                "chromers_token", "crossmess_sender", "recommender_token"}


def run(coro):
    return asyncio.run(coro)


def plain_vault(tmp_path, **settings):
    store = JsonStore(tmp_path / "state.json")
    for sid, values in settings.items():
        store.set(f"settings:{sid}", values)
    return Vault(None, store, FIELDS), store


# ---- the guardrails --------------------------------------------------------------------------------------

def test_every_secret_setting_names_a_known_credential():
    for plugin in PluginRegistry().discover():
        for f in plugin.settings:
            if f.secret:
                assert f.credential, f"{plugin.id}.{f.name} is secret but names no credential (core/credentials.py)"
                assert f.credential in credentials.CREDENTIALS, f"{plugin.id}.{f.name}: unknown {f.credential!r}"


def test_every_credential_is_used_and_none_was_dropped():
    used = {f.credential for p in PluginRegistry().discover() for f in p.settings if f.credential}
    assert set(credentials.CREDENTIALS) == used, "a credential nobody uses: retire it (RETIRED), don't delete it"
    gone = EVER_SHIPPED - set(credentials.CREDENTIALS) - set(credentials.RETIRED)
    assert not gone, f"{gone} vanished: their stored keys would be orphaned. Move them to RETIRED instead."
    assert EVER_SHIPPED >= set(credentials.CREDENTIALS), "add the new name to EVER_SHIPPED"
    for old in credentials.RETIRED:
        assert old not in credentials.CREDENTIALS and credentials.current(old) in credentials.CREDENTIALS


# ---- one copy, shared ------------------------------------------------------------------------------------

def test_a_key_saved_for_one_job_is_there_for_the_other(tmp_path):
    v, store = plain_vault(tmp_path)
    v.stage("daily_log", {"service_account_json": "{key}"})
    assert v.secrets_for("budget") == {"service_account_json": "{key}"}
    assert store.get(PLAIN) == {"credential:google_service_account": "{key}"}
    assert v.users("google_service_account") == ["budget", "daily_log"]


def test_a_blank_never_erases_a_key_but_remove_does(tmp_path):
    v, _ = plain_vault(tmp_path)
    v.stage("daily_log", {"service_account_json": "{key}"})
    v.stage("daily_log", {"service_account_json": "  "})
    assert v.secrets_for("budget") == {"service_account_json": "{key}"}
    v.remove("google_service_account")
    assert v.secrets_for("budget") == {} and v.secrets_for("daily_log") == {}


def test_an_account_token_is_still_cleared_by_a_blank(tmp_path):
    store = JsonStore(tmp_path / "state.json")
    store.set(ENABLED, True)
    v = Vault(FakeKeystore({"settings:account:google:refresh_token": "tok"}), store, FIELDS)
    run(v.unlock())
    run(v.save("account:google", {"refresh_token": ""}))  # signing out
    assert v.secrets_for("account:google") == {}


# ---- moving the old per-job copies ------------------------------------------------------------------------

def test_matching_old_copies_become_one(tmp_path):
    v, store = plain_vault(tmp_path, daily_log={"sheet_id": "S", "service_account_json": "{k}"},
                           budget={"service_account_json": "{k}"})
    assert store.get(PLAIN) == {"credential:google_service_account": "{k}"}
    assert store.get("settings:daily_log") == {"sheet_id": "S"} and store.get("settings:budget") == {}
    assert v.conflicts == {}


def test_different_old_copies_are_both_kept_until_one_is_saved(tmp_path):
    v, store = plain_vault(tmp_path, daily_log={"service_account_json": "{A}"}, budget={"service_account_json": "{B}"})
    assert v.conflicts == {"google_service_account": ["budget", "daily_log"]}
    assert v.secrets_for("daily_log")["service_account_json"] == "{A}"  # nothing lost, nothing switched
    assert v.secrets_for("budget")["service_account_json"] == "{B}"
    plain, _ = v.split("budget", {"service_account_json": ""})  # saving other settings keeps the copy
    assert plain == {"service_account_json": "{B}"}
    v.stage("daily_log", {"service_account_json": "{A}"})  # the one saved becomes the shared one...
    store.set("settings:daily_log", {})
    assert v.conflicts  # ...budget still has its own
    v.stage("budget", {"service_account_json": "{A}"})
    store.set("settings:budget", {})
    assert v.conflicts == {} and v.secrets_for("budget")["service_account_json"] == "{A}"


def test_old_vault_copies_move_to_the_name(tmp_path):
    store = JsonStore(tmp_path / "state.json")
    store.set(ENABLED, True)
    ks = FakeKeystore({"settings:daily_log:service_account_json": "{k}", "settings:budget:service_account_json": "{k}",
                       "settings:daily_log:fallback_api_key": "gem"})
    v = Vault(ks, store, FIELDS)
    run(v.unlock())
    assert ks.data == {"credential:google_service_account": "{k}", "credential:gemini_api_key": "gem"}
    assert v.secrets_for("budget") == {"service_account_json": "{k}"}


def test_plaintext_from_before_the_vault_moves_in_only_after_it_is_saved(tmp_path):
    store = JsonStore(tmp_path / "state.json")
    store.set(ENABLED, True)
    store.set("settings:daily_log", {"sheet_id": "S", "fallback_api_key": "gem"})
    ks = FakeKeystore()
    v = Vault(ks, store, FIELDS)
    run(v.unlock())
    assert ks.data == {"credential:gemini_api_key": "gem"} and store.get("settings:daily_log") == {"sheet_id": "S"}


def test_a_retired_name_moves_to_its_replacement(tmp_path, monkeypatch):
    monkeypatch.setitem(credentials.RETIRED, "google_key", "google_service_account")
    store = JsonStore(tmp_path / "state.json")
    store.set(PLAIN, {"credential:google_key": "{old}"})
    v = Vault(None, store, FIELDS)
    assert store.get(PLAIN) == {"credential:google_service_account": "{old}"}
    assert v.secrets_for("budget") == {"service_account_json": "{old}"}


@pytest.mark.parametrize("enabled", [False, True])
def test_turning_the_vault_off_and_on_keeps_the_named_keys(tmp_path, enabled):
    store = JsonStore(tmp_path / "state.json")
    store.set(ENABLED, enabled)
    ks = FakeKeystore()
    v = Vault(ks, store, FIELDS)
    run(v.unlock())
    run(v.save("daily_log", {"service_account_json": "{k}"}))
    run(v.disable() if enabled else v.enable())
    run(v.unlock())
    assert v.secrets_for("budget") == {"service_account_json": "{k}"}

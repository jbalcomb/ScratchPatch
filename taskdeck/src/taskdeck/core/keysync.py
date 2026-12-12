"""Sync the shared credentials with the keys service on the AI Workstation (taskdeck-keys/).

The device keeps its own copy (the vault, or ``state.json`` with the fingerprint lock off) and works from it
when the workstation can't be reached. A sync:

1. **Pulls** every credential the workstation has. One missing here is restored (a device that lost its
   keys gets them back). One changed on the workstation, and not changed here since the last sync, is
   updated here.
2. **Pushes** each one entered or changed here since the last sync (until then it's "not on the
   workstation yet"), with the revision this device last saw of it. If the workstation's copy changed
   meanwhile, it refuses, and the two values become a **conflict** for the user to settle (:meth:`resolve`).
   Nothing is overwritten silently.

A key missing here is never sent up as a removal: Android can erase the vault, and that must not erase the
workstation's copy too. Only :meth:`note_removed` (the user's explicit Remove) removes it there.

Values never appear in this module's state: only revisions and hashes of what was last in sync.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .credentials import CREDENTIALS
from .secrets import Ops, Vault
from .storage import JsonStore

STATE = "keys:sync"  # {"url", "device", "seen": {name: rev}, "synced": {name: hash}, "removed": [names]}
TOKEN = ("keys", "token")  # the device token: kept like the accounts' tokens (vault, or plain settings)
DEFAULT_URL = "https://imustai.tailc54221.ts.net:8449"

# (method, url, body, headers) -> (status, decoded JSON or None); raises on a network failure.
Transport = Callable[[str, str, Any, dict[str, str]], tuple[int, Any]]


class KeysUnavailable(Exception):
    """The workstation couldn't be reached, or refused this device; the message is shown to the user."""


@dataclass
class SyncResult:
    pulled: list[str] = field(default_factory=list)  # changed here from the workstation
    pushed: list[str] = field(default_factory=list)  # sent up
    conflicts: list[str] = field(default_factory=list)  # new conflicts (all of them: KeySync.conflicts)
    ops: Ops = field(default_factory=list)  # vault writes for Vault.persist

    def summary(self) -> str:
        parts = []
        if self.pulled:
            parts.append(f"{len(self.pulled)} from the workstation")
        if self.pushed:
            parts.append(f"{len(self.pushed)} sent to it")
        if self.conflicts:
            parts.append(f"{len(self.conflicts)} to choose")
        return "Keys: " + ", ".join(parts) if parts else "Keys in sync with the workstation"


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def http_transport(method: str, url: str, body: Any, headers: dict[str, str]) -> tuple[int, Any]:
    import json

    from taskdeck.shared import http

    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"Accept": "application/json", **headers}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    response = http.send(method, url, data, hdrs, timeout=15)
    return response.status, response.json()


class KeySync:
    def __init__(self, vault: Vault, store: JsonStore, transport: Transport | None = None):
        self.vault = vault
        self.store = store
        self.transport = transport or http_transport
        self.conflicts: dict[str, dict] = {}  # {name: the workstation's item} waiting for the user's choice
        self.last_error = ""
        self._lock = threading.Lock()

    # ---- state ----------------------------------------------------------------------------------

    def _state(self) -> dict:
        state = self.store.get(STATE, {})
        return dict(state) if isinstance(state, dict) else {}

    def _save(self, state: dict) -> None:
        self.store.set(STATE, state)

    @property
    def url(self) -> str:
        return str(self._state().get("url") or "")

    def token(self) -> str:
        sid, name = TOKEN
        if self.vault.available:
            return self.vault.secrets_for(sid).get(name, "")
        stored = self.store.get(f"settings:{sid}", {})
        return str((stored if isinstance(stored, dict) else {}).get(name) or "")

    @property
    def connected(self) -> bool:
        """Set up (the address is saved). Its token may still be locked in the vault."""
        return bool(self.url)

    def pending(self) -> list[str]:
        """Credentials changed or removed here that the workstation doesn't have yet."""
        state = self._state()
        synced, removed = state.get("synced", {}), state.get("removed", [])
        changed = [n for n, v in self.vault.named().items() if synced.get(n) != _hash(v) and n not in self.conflicts]
        return sorted(set(changed) | set(removed))

    # ---- connecting -------------------------------------------------------------------------------

    def connect(self, url: str, code: str, device: str) -> Ops:
        """Trade a pairing code (``python -m keys_service pair`` on the workstation) for this device's token.
        Returns the vault writes that save the token."""
        url = (url or DEFAULT_URL).strip().rstrip("/")
        status, body = self._call("POST", url, "/api/pair", {"code": code, "name": device}, token="")
        if status != 200 or not isinstance(body, dict) or not body.get("token"):
            raise KeysUnavailable(_error(status, body))
        sid, name = TOKEN
        if self.vault.available:
            ops = self.vault.stage(sid, {name: body["token"]})
        else:
            stored = self.store.get(f"settings:{sid}", {})
            self.store.set(f"settings:{sid}", {**(stored if isinstance(stored, dict) else {}), name: body["token"]})
            ops = []
        # A fresh start: nothing is "in sync" until the first sync compares both sides.
        self._save({"url": url, "device": body.get("device", ""), "seen": {}, "synced": {}, "removed": []})
        self.conflicts = {}
        return ops

    def disconnect(self) -> Ops:
        """Forget the workstation on this device (the keys here stay). Revoke it there too: ``revoke <id>``."""
        sid, name = TOKEN
        ops: Ops = []
        if self.vault.available and self.vault.unlocked:
            ops = self.vault.stage(sid, {name: ""})
        stored = self.store.get(f"settings:{sid}", {})
        if isinstance(stored, dict) and name in stored:
            self.store.set(f"settings:{sid}", {k: v for k, v in stored.items() if k != name})
        self.store.set(STATE, {})
        self.conflicts = {}
        return ops

    def note_removed(self, name: str) -> None:
        """The user removed a credential here: remove it on the workstation at the next sync."""
        if not self.connected:
            return
        state = self._state()
        state["removed"] = sorted(set(state.get("removed", [])) | {name})
        state.get("synced", {}).pop(name, None)
        self._save(state)

    # ---- syncing ------------------------------------------------------------------------------------

    def sync(self) -> SyncResult:
        """Pull, then push. Raises :class:`KeysUnavailable` if the workstation can't be reached (the keys
        here are untouched). Does nothing while the vault is locked."""
        result = SyncResult()
        if not self.connected or (self.vault.available and not self.vault.unlocked):
            return result
        if not self.token():  # erased with the vault (Android does that when fingerprints change)
            self.last_error = ("This device lost its connection to the workstation (with its saved keys). "
                               "Connect it again to get the keys back.")
            raise KeysUnavailable(self.last_error)
        with self._lock:
            status, body = self._call("GET", self.url, "/api/sync")
            if status != 200 or not isinstance(body, dict):
                raise KeysUnavailable(_error(status, body))
            state = self._state()
            seen, synced = state.setdefault("seen", {}), state.setdefault("synced", {})
            removed = set(state.setdefault("removed", []))
            local = self.vault.named()
            remote = {n: item for n, item in (body.get("credential") or {}).items()
                      if n in CREDENTIALS and isinstance(item, dict)}

            for name, item in remote.items():  # pull
                value, here = item.get("value"), local.get(name)
                if name in removed:
                    continue
                if value == here:
                    seen[name], synced[name] = item.get("rev", 0), _hash(here) if here else None
                    continue
                unchanged_here = here is None or synced.get(name) == _hash(here)
                if not unchanged_here:
                    continue  # changed on both sides: the push below finds out whether it's a conflict
                if value is None:  # removed on the workstation, not changed here since: remove here too
                    if here is not None:
                        result.ops += self.vault.remove(name)
                        result.pulled.append(name)
                    synced.pop(name, None)
                else:
                    result.ops += self.vault.set_named(name, value)
                    synced[name] = _hash(value)
                    result.pulled.append(name)
                seen[name] = item.get("rev", 0)
            synced = {k: v for k, v in synced.items() if v}
            state["synced"] = synced
            self._save(state)

            local = self.vault.named()
            for name in sorted(set(local) | removed):  # push
                value = None if name in removed else local[name]
                if value is not None and synced.get(name) == _hash(value):
                    continue
                if name in self.conflicts:
                    continue
                self._push(name, value, seen.get(name, 0), state, result)
            self._save(state)
        self.last_error = ""
        return result

    def _push(self, name: str, value: str | None, base: int | None, state: dict, result: SyncResult) -> None:
        if value is None:
            path = f"/api/credential/{name}" + (f"?base={base}" if base is not None else "")
            status, body = self._call("DELETE", self.url, path)
        else:
            status, body = self._call("PUT", self.url, f"/api/credential/{name}", {"value": value, "base": base})
        if status == 409 and isinstance(body, dict):
            self.conflicts[name] = body.get("current") or {}
            result.conflicts.append(name)
            return
        if status != 200 or not isinstance(body, dict):
            raise KeysUnavailable(_error(status, body))
        state["seen"][name] = body.get("rev", 0)
        if value is None:
            state["synced"].pop(name, None)
            state["removed"] = [n for n in state.get("removed", []) if n != name]
        else:
            state["synced"][name] = _hash(value)
        result.pushed.append(name)

    def resolve(self, name: str, keep_here: bool) -> SyncResult:
        """Settle a conflict: keep this device's value (sent up, replacing the workstation's), or take the
        workstation's (replacing this one's)."""
        result = SyncResult()
        current = self.conflicts.get(name)
        if current is None:
            return result
        with self._lock:
            state = self._state()
            state.setdefault("seen", {})
            state.setdefault("synced", {})
            if keep_here:
                removed = name in state.get("removed", [])
                value = None if removed else self.vault.named().get(name)
                self.conflicts.pop(name)
                self._push(name, value, None, state, result)
            else:
                value = current.get("value")
                if value is None:
                    result.ops += self.vault.remove(name)
                    state["synced"].pop(name, None)
                else:
                    result.ops += self.vault.set_named(name, value)
                    state["synced"][name] = _hash(value)
                state["seen"][name] = current.get("rev", 0)
                state["removed"] = [n for n in state.get("removed", []) if n != name]
                self.conflicts.pop(name)
                result.pulled.append(name)
            self._save(state)
        return result

    # ---- transport ------------------------------------------------------------------------------------

    def _call(self, method: str, url: str, path: str, body: Any = None, token: str | None = None):
        token = self.token() if token is None else token
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            return self.transport(method, url + path, body, headers)
        except Exception as exc:  # noqa: BLE001 -- any transport failure: the workstation is off, or Tailscale is
            self.last_error = f"Can't reach the workstation: {exc}"
            raise KeysUnavailable(self.last_error) from None


def _error(status: int, body: Any) -> str:
    detail = body.get("error") if isinstance(body, dict) else ""
    if status == 401:
        return detail or "This device isn't connected to the workstation any more. Connect it again."
    return f"The workstation answered {status}" + (f": {detail}" if detail else ".")



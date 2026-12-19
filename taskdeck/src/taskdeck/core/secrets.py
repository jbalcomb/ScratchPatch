"""Credentials vault: secret settings live in the phone's secure storage, not in state.json.

The settings marked ``secret=True`` (API keys, the Google key file...) are kept by a
:class:`SecretBackend`. On Android that is the system keystore, whose key is only
released after the user's fingerprint (or phone PIN), so the fingerprint acts as the
master key for every credential. Everything else stays in the plain JSON store.

Lifecycle:

* **Locked** at start. :meth:`Vault.unlock` reads everything from the backend, which asks
  for the fingerprint every time.
* **Unlocked**: secrets are served from memory.
* :meth:`Vault.lock` (on request, or after the app sat in the background) forgets them;
  the next unlock asks for the fingerprint again.

The vault is optional and off by default (Settings → Credentials → Fingerprint lock). Off,
or without a backend (desktop, tests, an APK built before the vault existed), secrets stay
in the JSON store exactly as before.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from .credentials import CREDENTIALS, RETIRED, current, storage_key
from .storage import JsonStore

KEYS_MARKER = "vault:keys"  # which secrets the vault should hold, to notice if Android erased them
ENABLED = "vault:enabled"  # the user's choice; unset = off, unless the vault already holds secrets
PLAIN = "credentials"  # with the vault off: the named credentials, {"credential:<name>": value}


class VaultError(Exception):
    """Unlocking failed or was cancelled; the message is shown to the user."""


class SecretBackend(Protocol):
    async def load_all(self, reason: str) -> dict[str, str]:
        """Ask for the fingerprint, then return every stored secret. Raise if refused."""

    async def put(self, key: str, value: str) -> None: ...

    async def delete(self, key: str) -> None: ...


def vault_key(settings_id: str, field: str) -> str:
    """Where a secret setting without a credential name is kept (the connected accounts' tokens), and where
    every secret was kept before credentials had names."""
    return f"settings:{settings_id}:{field}"


Ops = list[tuple[str, "str | None"]]


class Vault:
    def __init__(self, backend: SecretBackend | None, store: JsonStore,
                 secret_fields: dict[str, set[str] | dict[str, str]]):
        """``secret_fields`` maps a settings id (job id) to its secret settings: {field: credential name}
        (core/credentials.py), or a set of fields kept per job (the accounts' tokens)."""
        self.backend = backend
        self.store = store
        self.secret_fields: dict[str, dict[str, str]] = {
            k: (dict(v) if isinstance(v, dict) else dict.fromkeys(v, "")) for k, v in secret_fields.items() if v}
        self._cache: dict[str, str] | None = None
        self._lock = asyncio.Lock()
        self.lost: list[str] = []  # secrets Android erased (e.g. a new fingerprint was added)
        # Credentials whose jobs held different values before they were shared: {name: [settings ids]}.
        # Each job keeps its own copy until one is saved, which becomes the shared one.
        self.conflicts: dict[str, list[str]] = {}
        self._after_persist: list[tuple[str, str]] = []  # (settings id, field) plain copies to drop once saved
        if not self.available:
            self.migrate()

    @property
    def supported(self) -> bool:
        """This app build can keep a vault (the Android plugins are installed)."""
        return self.backend is not None

    @property
    def enabled(self) -> bool:
        # Default off, but never strand secrets already moved into the vault before the switch existed.
        return bool(self.store.get(ENABLED, bool(self.store.get(KEYS_MARKER))))

    @property
    def available(self) -> bool:
        """The vault is in use: supported and switched on."""
        return self.supported and self.enabled

    @property
    def unlocked(self) -> bool:
        return not self.available or self._cache is not None

    def protects(self, settings_id: str) -> bool:
        """Does this job's settings include secrets the vault keeps?"""
        return self.available and settings_id in self.secret_fields

    def needs_unlock(self, settings_id: str) -> bool:
        return self.protects(settings_id) and not self.unlocked

    def credential(self, settings_id: str, field: str) -> str:
        """The credential name a secret setting is stored under ("" = kept per job)."""
        return current(self.secret_fields.get(settings_id, {}).get(field, ""))

    def users(self, name: str) -> list[str]:
        """The settings ids that use a credential."""
        return sorted(sid for sid, fields in self.secret_fields.items()
                      if any(current(c) == name for c in fields.values()))

    def routed(self, settings_id: str) -> dict[str, str]:
        """The job's secret settings this class keeps: all of them with the vault on; with it off, the named
        credentials (the accounts' tokens then stay in the job's plain settings, as always)."""
        fields = self.secret_fields.get(settings_id, {})
        return dict(fields) if self.available else {f: c for f, c in fields.items() if c}

    # ---- where values are -----------------------------------------------------------------

    def _values(self) -> dict[str, str]:
        if self.available:
            return self._cache if self._cache is not None else {}
        stored = self.store.get(PLAIN, {})
        return stored if isinstance(stored, dict) else {}

    def _plain_settings(self, settings_id: str) -> dict:
        stored = self.store.get(f"settings:{settings_id}", {})
        return stored if isinstance(stored, dict) else {}

    def _legacy(self, settings_id: str, field: str) -> str:
        """A job's own copy of a named credential, from before credentials had names."""
        value = self._values().get(vault_key(settings_id, field)) if self.available else None
        return str(value or self._plain_settings(settings_id).get(field) or "").strip()

    def _set(self, key: str, value: str) -> Ops:
        if self.available:
            if self._cache.get(key) == value:
                return []
            self._cache[key] = value
            return [(key, value)]
        values = dict(self._values())
        if values.get(key) != value:
            values[key] = value
            self.store.set(PLAIN, values)
        return []

    def _del(self, key: str) -> Ops:
        if self.available:
            if key not in self._cache:
                return []
            del self._cache[key]
            return [(key, None)]
        values = dict(self._values())
        if values.pop(key, None) is not None:
            self.store.set(PLAIN, values)
        return []

    def _drop_legacy(self, settings_id: str, field: str) -> Ops:
        """Remove a job's own copy (after the shared one is saved: the plain copy goes once that's persisted)."""
        ops = self._del(vault_key(settings_id, field)) if self.available else []
        if field in self._plain_settings(settings_id):
            if self.available:
                self._after_persist.append((settings_id, field))
            else:
                self._drop_plain(settings_id, field)
        return ops

    def _drop_plain(self, settings_id: str, field: str) -> None:
        stored = dict(self._plain_settings(settings_id))
        if stored.pop(field, None) is not None:
            self.store.set(f"settings:{settings_id}", stored)

    # ---- reading and writing settings ----------------------------------------------

    def split(self, settings_id: str, values: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
        """(plain values for the JSON store, secret values for :meth:`stage`)."""
        routed = self.routed(settings_id)
        plain = {k: v for k, v in values.items() if k not in routed}
        secret = {k: str(v or "") for k, v in values.items() if k in routed}
        if not self.available:  # a job's own copy (a conflict) stays until a value is entered
            for field, value in secret.items():
                if not value.strip() and self._legacy(settings_id, field):
                    plain[field] = self._legacy(settings_id, field)
        return plain, secret

    def secrets_for(self, settings_id: str) -> dict[str, str]:
        """The job's secrets, or {} while locked. A job's own copy of a credential (left by a conflict) wins."""
        if self.available and self._cache is None:
            return {}
        values, out = self._values(), {}
        for field, name in self.routed(settings_id).items():
            name = current(name)
            if name:
                value = self._legacy(settings_id, field) or values.get(storage_key(name), "")
            else:
                value = values.get(vault_key(settings_id, field), "")
            if value:
                out[field] = value
        return out

    def stage(self, settings_id: str, secrets: dict[str, str]) -> Ops:
        """Apply secrets now and return the writes for :meth:`persist`. A blank never removes a named
        credential (only :meth:`remove` does); for the accounts' tokens a blank removes it (signing out)."""
        if not secrets:
            return []
        if self.available and self._cache is None:
            raise VaultError("Unlock your credentials first.")
        ops: Ops = []
        for field, value in secrets.items():
            name = self.credential(settings_id, field)
            if name:
                if not value.strip():
                    continue
                ops += self._set(storage_key(name), value)
                ops += self._drop_legacy(settings_id, field)
                if not self._conflicting(name):
                    self.conflicts.pop(name, None)
            elif value.strip():
                ops += self._set(vault_key(settings_id, field), value)
            else:
                ops += self._del(vault_key(settings_id, field))
        self._remember_keys()
        return ops

    def remove(self, name: str) -> Ops:
        """Delete a named credential everywhere, for every job that uses it (asked for explicitly)."""
        if self.available and self._cache is None:
            raise VaultError("Unlock your credentials first.")
        ops = self._del(storage_key(name))
        for sid in self.users(name):
            for field, n in self.secret_fields[sid].items():
                if current(n) == name:
                    ops += self._drop_legacy(sid, field)
        self.conflicts.pop(name, None)
        self._remember_keys()
        return ops

    def stored(self, name: str) -> bool:
        return bool(self._values().get(storage_key(name)))

    def named(self) -> dict[str, str]:
        """{credential name: value} of the shared credentials on this device (what the keys service syncs).
        Empty while locked."""
        if self.available and self._cache is None:
            return {}
        values = self._values()
        return {n: values[storage_key(n)] for n in CREDENTIALS if values.get(storage_key(n))}

    def set_named(self, name: str, value: str) -> Ops:
        """Set a shared credential by name (from the keys service). Jobs' own copies (a conflict) stay."""
        if self.available and self._cache is None:
            raise VaultError("Unlock your credentials first.")
        if not value.strip():
            return []
        ops = self._set(storage_key(name), value)
        self._remember_keys()
        return ops

    async def persist(self, ops: Ops) -> None:
        for key, value in ops:
            if value is None:
                await self.backend.delete(key)
            else:
                await self.backend.put(key, value)
        for settings_id, field in self._after_persist:
            self._drop_plain(settings_id, field)
        self._after_persist = []

    async def save(self, settings_id: str, secrets: dict[str, str]) -> None:
        await self.persist(self.stage(settings_id, secrets))

    # ---- moving older copies to their names ---------------------------------------------

    def _conflicting(self, name: str) -> bool:
        return any(self._legacy(sid, f) for sid in self.users(name)
                   for f, n in self.secret_fields[sid].items() if current(n) == name)

    def migrate(self) -> Ops:
        """Move keys to their credential names: from a retired name, and each job's own copy from before
        credentials had names. Never loses one: if the jobs' copies differ, each keeps its own (a conflict)
        until one is saved. Returns the vault writes (the shared copy first, then the removals)."""
        ops: Ops = []
        values = self._values()
        for old in RETIRED:
            if values.get(storage_key(old)):
                if not values.get(storage_key(current(old))):
                    ops += self._set(storage_key(current(old)), values[storage_key(old)])
                ops += self._del(storage_key(old))
        found: dict[str, list[tuple[str, str, str]]] = {}
        for sid, fields in self.secret_fields.items():
            for field, name in fields.items():
                if name and (value := self._legacy(sid, field)):
                    found.setdefault(current(name), []).append((sid, field, value))
        self.conflicts = {}
        for name, copies in found.items():
            shared = self._values().get(storage_key(name), "")
            distinct = {v for _, _, v in copies} | ({shared} if shared else set())
            if len(distinct) > 1:
                self.conflicts[name] = sorted({sid for sid, _, _ in copies})
                continue
            ops += self._set(storage_key(name), distinct.pop())
            for sid, field, _ in copies:
                ops += self._drop_legacy(sid, field)
        if self.available:  # credentials kept while the vault was off move in, then leave state.json
            for key, value in dict(self.store.get(PLAIN, {}) or {}).items():
                if value and key not in self._cache:
                    ops += self._set(key, value)
        return ops

    # ---- locking ----------------------------------------------------------------------

    async def unlock(self, reason: str = "Unlock your TaskDeck credentials") -> None:
        """Ask for the fingerprint and load the secrets. Raises VaultError if that fails."""
        if self.unlocked:
            return
        async with self._lock:
            if self._cache is not None:
                return
            try:
                values = await self.backend.load_all(reason)
            except VaultError:
                raise
            except Exception as exc:  # the platform's own error (cancelled, no screen lock, ...)
                raise VaultError(_explain(exc)) from None
            self._cache = {k: v for k, v in (values or {}).items()
                           if isinstance(v, str) and k.startswith(("settings:", "credential:"))}
            expected = self.store.get(KEYS_MARKER, [])
            self.lost = sorted(k for k in expected if k not in self._cache)
            await self._migrate_plaintext()
            await self.persist(self.migrate())
            if self.store.get(PLAIN):
                plain = {k: v for k, v in self.store.get(PLAIN, {}).items() if self._cache.get(k) != v}
                self.store.set(PLAIN, plain)
            self._remember_keys()

    def lock(self) -> None:
        if self.available:
            self._cache = None

    async def enable(self) -> None:
        """Switch the fingerprint lock on: unlock (fingerprint), which moves the secrets in."""
        if not self.supported:
            raise VaultError("This needs the latest APK (the fingerprint lock is built into the app).")
        if self.available:
            return
        self._cache = None
        self.store.set(ENABLED, True)
        try:
            await self.unlock("Turn on the fingerprint lock")
        except VaultError:
            self.store.set(ENABLED, False)
            raise

    async def disable(self) -> None:
        """Switch it off: after the fingerprint, move every secret back into the JSON store."""
        if not self.available:
            self.store.set(ENABLED, False)
            return
        await self.unlock("Turn off the fingerprint lock")
        cache = dict(self._cache or {})
        plain = dict(self.store.get(PLAIN, {}) or {})
        plain.update({k: v for k, v in cache.items() if k.startswith("credential:")})
        self.store.set(PLAIN, plain)  # plain copies first, then remove from the vault
        for settings_id, fields in self.secret_fields.items():
            own = {f: cache[vault_key(settings_id, f)] for f in fields if vault_key(settings_id, f) in cache}
            if own:
                self.store.set(f"settings:{settings_id}", {**self._plain_settings(settings_id), **own})
        for key in cache:
            await self.backend.delete(key)
        self._cache = None
        self.store.set(KEYS_MARKER, [])
        self.store.set(ENABLED, False)
        self.migrate()

    async def _migrate_plaintext(self) -> None:
        """Move per-job secrets written before the vault existed out of state.json (vault first, then
        delete). Named credentials are moved by :meth:`migrate`."""
        for settings_id, fields in self.secret_fields.items():
            names = {f for f, c in fields.items() if not c}
            stored = self._plain_settings(settings_id)
            if not names & stored.keys():
                continue
            moving = {k: str(stored[k] or "") for k in names & stored.keys()}
            await self.save(settings_id, {k: v for k, v in moving.items() if v.strip()})
            self.store.set(f"settings:{settings_id}", {k: v for k, v in stored.items() if k not in names})

    def _remember_keys(self) -> None:
        if self._cache is None:
            return
        keys = sorted(self._cache)
        if self.store.get(KEYS_MARKER) != keys:
            self.store.set(KEYS_MARKER, keys)


def _explain(exc: Exception) -> str:
    text = str(exc) or type(exc).__name__
    low = text.lower()
    if any(w in low for w in ("cancel", "negative button", "user canceled")):
        return "Unlock cancelled."
    if any(w in low for w in ("no biometric", "not enrolled", "nobiometrics", "no credentials", "not secure",
                              "keyguard", "screen lock")):
        return "Set up a fingerprint or screen lock on the phone first (Android Settings → Security)."
    if "lockout" in low:
        return "Too many attempts. Wait a moment, or unlock with your phone PIN."
    return f"Couldn't unlock your credentials: {text}"

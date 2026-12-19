"""The master copy of TaskDeck's credentials and job settings, and the devices allowed to read and change them.

SQLite in the data folder (0700, the database 0600). Values are stored as they are: the workstation's
own disk and permissions protect them, like ~/.config/secrets.env. The encrypted backup file (stage 3)
is what leaves the machine.

Two kinds of item: ``credential`` (a key, by its shared name) and ``settings`` (one job's plain settings, a
JSON object, by the job's id). Every change bumps one revision counter. A device remembers the revision it
last saw for each item
and sends it back with a change (``base``): if the item changed since, the change is refused as a
conflict, so neither copy is overwritten without someone choosing.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I: read off a screen and typed on a phone
CODE_LENGTH = 8
CODE_MINUTES = 10
MAX_CODE_TRIES = 5  # wrong codes before every open code is cancelled
MAX_VALUE = 64 * 1024  # a Google key file is ~2.4 KB
KINDS = ("credential", "settings")

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
    kind TEXT NOT NULL, name TEXT NOT NULL, value TEXT, rev INTEGER NOT NULL, updated REAL NOT NULL,
    device TEXT NOT NULL, PRIMARY KEY (kind, name)
);  -- value NULL = removed (kept so devices learn of the removal)
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE,
    created REAL NOT NULL, last_seen REAL, revoked REAL
);
CREATE TABLE IF NOT EXISTS codes (code_hash TEXT PRIMARY KEY, expires REAL NOT NULL);
CREATE TABLE IF NOT EXISTS log (
    at REAL NOT NULL, device TEXT NOT NULL, action TEXT NOT NULL, kind TEXT, name TEXT
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


class KeysError(Exception):
    status = 400


class Unauthorized(KeysError):
    status = 401


class NotFound(KeysError):
    status = 404


class Conflict(KeysError):
    status = 409

    def __init__(self, current: dict):
        super().__init__("Changed on the workstation since this device last saw it.")
        self.current = current


@dataclass(frozen=True)
class Device:
    id: str
    name: str


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def check_name(kind: str, name: str) -> str:
    if kind not in KINDS:
        raise NotFound(f"No such kind of item: {kind!r}.")
    if not NAME.fullmatch(name or ""):
        raise KeysError(f"Not a {kind} name: {name!r} (lower case letters, digits and _).")
    return name


class Store:
    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)
        path = self.folder / "keys.sqlite3"
        new = not path.exists()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        if new:
            os.chmod(path, 0o600)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()

    # ---- revisions -------------------------------------------------------------------------------------

    def revision(self) -> int:  # callers hold self.lock, or don't mind a moment's staleness
        row = self.db.execute("SELECT value FROM meta WHERE key = 'rev'").fetchone()
        return int(row["value"]) if row else 0

    def _next_rev(self) -> int:
        rev = self.revision() + 1
        self.db.execute("INSERT INTO meta (key, value) VALUES ('rev', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(rev),))
        return rev

    # ---- items -------------------------------------------------------------------------------------------

    def items(self, kind: str, since: int = 0) -> dict[str, dict]:
        """{name: {value (None = removed), rev, updated, device}} of one kind, changed after revision ``since``."""
        with self.lock:
            rows = self.db.execute("SELECT * FROM items WHERE kind = ? AND rev > ? ORDER BY name",
                                   (kind, since)).fetchall()
        return {r["name"]: {"value": r["value"], "rev": r["rev"], "updated": r["updated"], "device": r["device"]}
                for r in rows}

    def snapshot(self, since: int = 0) -> dict:
        """Everything changed after ``since``, and the revision it's as of (send that back as ``since``)."""
        with self.lock:
            rev = self.revision()
        return {"rev": rev, **{kind: self.items(kind, since) for kind in KINDS}}

    def _current(self, kind: str, name: str) -> dict | None:
        row = self.db.execute("SELECT * FROM items WHERE kind = ? AND name = ?", (kind, name)).fetchone()
        return row and {"value": row["value"], "rev": row["rev"], "updated": row["updated"], "device": row["device"]}

    def put(self, device: Device, kind: str, name: str, value: str | None, base: int | None) -> dict:
        """Set (or, with ``value`` None, remove) an item. ``base``: the revision this device last saw of it
        (0 = it had none). A change on top of a newer one is a :class:`Conflict`; ``base`` None means
        "replace whatever is there" (the device's user chose to)."""
        check_name(kind, name)
        if value is not None:
            if not isinstance(value, str) or not value.strip():
                raise KeysError("An empty value isn't saved. To remove a key, remove it.")
            if len(value) > MAX_VALUE:
                raise KeysError(f"Too long ({len(value):,} characters).")
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                current = self._current(kind, name)
                if (current["value"] if current else None) == value:  # already so: nothing to change
                    self.db.execute("COMMIT")
                    return current or {"value": None, "rev": 0, "updated": 0, "device": ""}
                if base is not None and (current["rev"] if current else 0) != base:
                    raise Conflict(current or {"value": None, "rev": 0, "updated": 0, "device": ""})
                rev = self._next_rev()
                now = time.time()
                self.db.execute(
                    "INSERT INTO items (kind, name, value, rev, updated, device) VALUES (?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(kind, name) DO UPDATE SET value = excluded.value, rev = excluded.rev, "
                    "updated = excluded.updated, device = excluded.device",
                    (kind, name, value, rev, now, device.name))
                self._log(device, "remove" if value is None else "set", kind, name)
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
        return {"value": value, "rev": rev, "updated": now, "device": device.name}

    # ---- devices -----------------------------------------------------------------------------------------

    def new_code(self) -> str:
        """A one-time code (10 minutes) a device trades for its own token. Shown on the workstation."""
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        with self.lock:
            self.db.execute("DELETE FROM codes WHERE expires < ?", (time.time(),))
            self.db.execute("INSERT INTO codes VALUES (?, ?)", (_hash(code), time.time() + CODE_MINUTES * 60))
            self.db.execute("DELETE FROM meta WHERE key = 'code_tries'")
        return code

    def pair(self, code: str, name: str) -> tuple[Device, str]:
        """Trade a code for a device token (returned once; only its hash is kept)."""
        name = " ".join(str(name or "").split())[:60] or "Device"
        code = re.sub(r"[\s-]", "", str(code or "")).upper()
        with self.lock:
            row = self.db.execute("SELECT code_hash FROM codes WHERE code_hash = ? AND expires >= ?",
                                  (_hash(code), time.time())).fetchone()
            if row is None:
                tries = int((self.db.execute("SELECT value FROM meta WHERE key = 'code_tries'").fetchone()
                             or {"value": "0"})["value"]) + 1
                if tries >= MAX_CODE_TRIES:  # someone guessing: no code works any more
                    self.db.execute("DELETE FROM codes")
                    self.db.execute("DELETE FROM meta WHERE key = 'code_tries'")
                else:
                    self.db.execute("INSERT INTO meta VALUES ('code_tries', ?) ON CONFLICT(key) DO UPDATE "
                                    "SET value = excluded.value", (str(tries),))
                raise Unauthorized("That code is wrong or expired. Make a new one on the workstation.")
            self.db.execute("DELETE FROM codes WHERE code_hash = ?", (row["code_hash"],))
            token = secrets.token_urlsafe(32)
            device = Device(secrets.token_hex(4), name)
            self.db.execute("INSERT INTO devices (id, name, token_hash, created) VALUES (?, ?, ?, ?)",
                            (device.id, device.name, _hash(token), time.time()))
            self._log(device, "paired", None, None)
        return device, token

    def device(self, token: str) -> Device:
        """The device a token belongs to; Unauthorized if none (or revoked)."""
        wanted = _hash(token or "")
        with self.lock:
            for row in self.db.execute("SELECT id, name, token_hash FROM devices WHERE revoked IS NULL").fetchall():
                if hmac.compare_digest(row["token_hash"], wanted):
                    self.db.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (time.time(), row["id"]))
                    return Device(row["id"], row["name"])
        raise Unauthorized("This device isn't connected (or was disconnected). Connect it again.")

    def devices(self) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT id, name, created, last_seen, revoked FROM devices ORDER BY created")]

    def revoke(self, device_id: str) -> None:
        with self.lock:
            done = self.db.execute("UPDATE devices SET revoked = ? WHERE id = ? AND revoked IS NULL",
                                   (time.time(), device_id)).rowcount
        if not done:
            raise NotFound(f"No connected device {device_id!r}.")
        with self.lock:
            self._log(Device(device_id, "workstation"), "revoked", None, device_id)

    def _log(self, device: Device, action: str, kind: str | None, name: str | None) -> None:
        self.db.execute("INSERT INTO log VALUES (?, ?, ?, ?, ?)", (time.time(), device.name, action, kind, name))

    def history(self, limit: int = 50) -> list[dict]:
        """Who changed what, newest first (never values)."""
        with self.lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM log ORDER BY at DESC LIMIT ?", (limit,))]

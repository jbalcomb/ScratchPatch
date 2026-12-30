"""SQLite persistence for snapshots, drift findings, perf samples, and ntfy alerts.

Uses WAL journal mode and busy_timeout so concurrent CLI / tray / scheduled-task
processes can safely share the database without failing on transient locks.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    area TEXT NOT NULL,
    hostname TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snapshots_area_time
    ON snapshots(hostname, area, captured_at DESC);

CREATE TABLE IF NOT EXISTS perf_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    hostname TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    cpu_pct REAL,
    mem_pct REAL,
    disk_free_gb REAL,
    pending_reboot INTEGER NOT NULL DEFAULT 0,
    defender_cpu_pct REAL,
    top_process TEXT,
    payload_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_perf_time
    ON perf_samples(hostname, captured_at DESC);

CREATE TABLE IF NOT EXISTS alert_history (
    fingerprint TEXT PRIMARY KEY,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    last_sent_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT ''
);
"""


class PcJrStore:
    def __init__(self, db_path: Path, busy_timeout_ms: int = 10_000) -> None:
        self.db_path = db_path
        self.busy_timeout_ms = busy_timeout_ms
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=self.busy_timeout_ms / 1000.0,
            isolation_level=None,
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout = {int(self.busy_timeout_ms)}")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(SCHEMA_SQL)
        finally:
            conn.close()

    def save_snapshot(self, area: str, hostname: str, status: str, payload: dict[str, Any]) -> int:
        captured_at = payload.get("captured_at") or utc_now_iso()
        with self._tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO snapshots (area, hostname, captured_at, status, payload_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (area, hostname.lower(), captured_at, status, json.dumps(payload, ensure_ascii=False)),
            )
            return int(cur.lastrowid)

    def latest_snapshots(self, hostname: str) -> dict[str, dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT s.area, s.captured_at, s.status, s.payload_json
                FROM snapshots s
                JOIN (
                    SELECT area, MAX(id) AS max_id
                    FROM snapshots
                    WHERE hostname = ?
                    GROUP BY area
                ) latest ON s.id = latest.max_id
                ORDER BY s.area
                """,
                (hostname.lower(),),
            ).fetchall()
        finally:
            conn.close()
        result: dict[str, dict[str, Any]] = {}
        for row in rows:
            payload = json.loads(row["payload_json"])
            payload.setdefault("captured_at", row["captured_at"])
            payload.setdefault("status", row["status"])
            result[row["area"]] = payload
        return result

    def save_perf_sample(self, hostname: str, payload: dict[str, Any], pending_reboot: bool = False) -> int:
        captured_at = payload.get("captured_at") or utc_now_iso()
        top_procs = payload.get("top_processes") or []
        top_name = top_procs[0].get("name", "") if top_procs and isinstance(top_procs[0], dict) else ""
        with self._tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO perf_samples (
                    hostname, captured_at, cpu_pct, mem_pct, disk_free_gb,
                    pending_reboot, defender_cpu_pct, top_process, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    hostname.lower(),
                    captured_at,
                    payload.get("cpu_pct"),
                    payload.get("mem_pct"),
                    payload.get("disk_free_gb"),
                    1 if pending_reboot else 0,
                    payload.get("defender_cpu_pct"),
                    top_name,
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
            return int(cur.lastrowid)

    def recent_perf_samples(self, hostname: str, limit: int = 20) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT captured_at, cpu_pct, mem_pct, disk_free_gb,
                       pending_reboot, defender_cpu_pct, top_process
                FROM perf_samples
                WHERE hostname = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (hostname.lower(), limit),
            ).fetchall()
        finally:
            conn.close()
        return [
            {
                "captured_at": r["captured_at"],
                "cpu_pct": r["cpu_pct"],
                "mem_pct": r["mem_pct"],
                "disk_free_gb": r["disk_free_gb"],
                "pending_reboot": bool(r["pending_reboot"]),
                "defender_cpu_pct": r["defender_cpu_pct"],
                "top_process": r["top_process"],
            }
            for r in rows
        ]

    def can_send_alert(self, fingerprint: str, cooldown_minutes: int, now: float | None = None) -> bool:
        current = time.time() if now is None else now
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT last_sent_at FROM alert_history WHERE fingerprint = ?",
                (fingerprint,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return True
        return (current - float(row["last_sent_at"])) >= (cooldown_minutes * 60.0)

    def mark_alert_sent(self, fingerprint: str, severity: str, title: str, now: float | None = None) -> None:
        current = time.time() if now is None else now
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO alert_history (fingerprint, severity, title, last_sent_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(fingerprint) DO UPDATE SET
                    severity = excluded.severity,
                    title = excluded.title,
                    last_sent_at = excluded.last_sent_at
                """,
                (fingerprint, severity, title, current),
            )

    def enqueue_alert(self, fingerprint: str, severity: str, title: str, message: str, last_error: str) -> int:
        with self._tx() as conn:
            cur = conn.execute(
                """
                INSERT INTO alert_queue (fingerprint, severity, title, message, created_at, attempts, last_error)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (fingerprint, severity, title, message, utc_now_iso(), last_error),
            )
            return int(cur.lastrowid)

    def queued_alerts(self, limit: int = 50) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                """
                SELECT id, fingerprint, severity, title, message, created_at, attempts, last_error
                FROM alert_queue
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def remove_queued_alert(self, alert_id: int) -> None:
        with self._tx() as conn:
            conn.execute("DELETE FROM alert_queue WHERE id = ?", (alert_id,))

    def record_queued_alert_failure(self, alert_id: int, error: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE alert_queue SET attempts = attempts + 1, last_error = ? WHERE id = ?",
                (error, alert_id),
            )

    def queue_count(self) -> int:
        conn = self._connect()
        try:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM alert_queue").fetchone()
        finally:
            conn.close()
        return int(row["cnt"]) if row else 0

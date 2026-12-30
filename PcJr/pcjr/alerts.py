"""Resilient ntfy alert client with retries, backoff, dedup, and offline queueing."""

from __future__ import annotations

import hashlib
import http.client
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable

from pcjr.config import PcJrConfig, Secrets
from pcjr.store import PcJrStore

SEVERITY_RANK = {"info": 1, "warn": 2, "urgent": 3}
NTFY_PRIORITY = {"info": "default", "warn": "high", "urgent": "urgent"}
NTFY_TAGS = {"info": "information_source", "warn": "warning", "urgent": "rotating_light"}


@dataclass
class SendResult:
    delivered: bool
    queued: bool = False
    skipped: bool = False
    status_code: int | None = None
    attempts: int = 0
    error: str = ""


def make_fingerprint(severity: str, title: str, message: str) -> str:
    digest = hashlib.sha256(f"{severity}|{title}|{message}".encode("utf-8")).hexdigest()
    return digest[:16]


def _default_sleep(seconds: float) -> None:
    time.sleep(seconds)


class NtfyClient:
    def __init__(
        self,
        secrets: Secrets,
        store: PcJrStore,
        config: PcJrConfig,
        opener: Callable[..., object] | None = None,
        sleeper: Callable[[float], None] = _default_sleep,
    ) -> None:
        self.secrets = secrets
        self.store = store
        self.config = config
        self.opener = opener or urllib.request.urlopen
        self.sleeper = sleeper

    @property
    def configured(self) -> bool:
        return bool(self.secrets.ntfy_url and self.secrets.ntfy_topic)

    def _endpoint(self) -> str:
        return f"{self.secrets.ntfy_url}/{self.secrets.ntfy_topic}"

    def _post_once(self, severity: str, title: str, message: str, timeout: float) -> tuple[bool, int | None, bool, str]:
        headers = {
            "Title": title,
            "Priority": NTFY_PRIORITY.get(severity, "default"),
            "Tags": NTFY_TAGS.get(severity, "computer"),
            "Content-Type": "text/plain; charset=utf-8",
        }
        if self.secrets.ntfy_token:
            headers["Authorization"] = f"Bearer {self.secrets.ntfy_token}"

        req = urllib.request.Request(
            self._endpoint(),
            data=message.encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with self.opener(req, timeout=timeout) as resp:  # type: ignore[attr-defined]
                code = int(getattr(resp, "status", 200))
                # Read response body to catch dropped connections / IncompleteRead.
                resp.read()
                if 200 <= code < 300:
                    return True, code, False, ""
                retryable = code >= 500 or code == 429
                return False, code, retryable, f"HTTP {code}"
        except urllib.error.HTTPError as exc:
            code = int(exc.code)
            retryable = code >= 500 or code == 429
            return False, code, retryable, f"HTTP {code}: {exc.reason}"
        except (
            urllib.error.URLError,
            TimeoutError,
            socket.timeout,
            http.client.IncompleteRead,
            http.client.HTTPException,
            ConnectionError,
            OSError,
        ) as exc:
            return False, None, True, f"{type(exc).__name__}: {exc}"

    def _deliver_with_retries(self, severity: str, title: str, message: str) -> SendResult:
        timeout = max(1.0, self.config.get_float("alerts", "timeout_seconds", 10.0))
        max_retries = max(0, self.config.get_int("alerts", "max_retries", 3))
        backoff = max(0.0, self.config.get_float("alerts", "backoff_seconds", 1.5))

        last_code: int | None = None
        last_err = ""
        attempts = 0

        for attempt in range(max_retries + 1):
            attempts = attempt + 1
            ok, code, retryable, err = self._post_once(severity, title, message, timeout=timeout)
            last_code = code
            last_err = err
            if ok:
                return SendResult(delivered=True, status_code=code, attempts=attempts)
            if not retryable or attempt >= max_retries:
                break
            self.sleeper(backoff * (2 ** attempt))

        return SendResult(delivered=False, status_code=last_code, attempts=attempts, error=last_err)

    def send(
        self,
        severity: str,
        title: str,
        message: str,
        fingerprint: str | None = None,
        force: bool = False,
    ) -> SendResult:
        sev = severity.lower()
        min_sev = self.config.get("alerts", "min_severity", "warn").lower()
        if not force:
            if not self.config.get_bool("alerts", "enabled", True):
                return SendResult(delivered=False, skipped=True, error="alerts disabled")
            if SEVERITY_RANK.get(sev, 1) < SEVERITY_RANK.get(min_sev, 2):
                return SendResult(delivered=False, skipped=True, error="below min_severity")

        if not self.configured:
            return SendResult(delivered=False, skipped=True, error="ntfy not configured")

        fp = fingerprint or make_fingerprint(sev, title, message)
        cooldown = self.config.get_int("alerts", "cooldown_minutes", 360)
        if not force and not self.store.can_send_alert(fp, cooldown):
            return SendResult(delivered=False, skipped=True, error="cooldown active")

        result = self._deliver_with_retries(sev, title, message)
        if result.delivered:
            self.store.mark_alert_sent(fp, sev, title)
            return result

        self.store.enqueue_alert(fp, sev, title, message, result.error)
        result.queued = True
        return result

    def flush_queue(self, limit: int = 20) -> dict[str, int]:
        stats = {"sent": 0, "failed": 0, "remaining": 0}
        if not self.configured:
            stats["remaining"] = self.store.queue_count()
            return stats

        for item in self.store.queued_alerts(limit=limit):
            result = self._deliver_with_retries(item["severity"], item["title"], item["message"])
            if result.delivered:
                self.store.remove_queued_alert(item["id"])
                self.store.mark_alert_sent(item["fingerprint"], item["severity"], item["title"])
                stats["sent"] += 1
            else:
                self.store.record_queued_alert_failure(item["id"], result.error)
                stats["failed"] += 1
        stats["remaining"] = self.store.queue_count()
        return stats

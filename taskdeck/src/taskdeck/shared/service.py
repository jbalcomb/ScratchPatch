"""A JSON service on the AI Workstation, reached over Tailscale at the address in a job setting.

Shared by the jobs that talk to such services (Photo OCR, PDF Parser, Playlist recording): the request, with the service's
``{"error": ...}`` or a network failure turned into a StepError that says why (e.g. the phone isn't on
Tailscale); the checks of the address as entered; and GET /api/health.
"""

from __future__ import annotations

import json
import os
import urllib.parse
from typing import Any

from taskdeck.core import Problem, StepError

from . import http, tailscale


# A courtesy check when a job opens: definite failures (no such name, refused) come back at once; a service
# that doesn't answer within this long is only a warning, never a block (docs/DECISIONS.md).
HEALTH_TIMEOUT = 5


def _cut_off(exc: http.HttpError) -> bool:
    """The connection was closed by the other end mid-request (broken pipe, reset), not refused or timed out."""
    return exc.status is None and not exc.timed_out and any(
        word in str(exc).lower() for word in ("broken pipe", "connection reset", "connection aborted"))


class Service:
    def __init__(self, name: str, example_url: str, setting: str = "service_url", token_setting: str = ""):
        self.name = name                # as the user knows it: "photo OCR service"
        self.example_url = example_url  # shown when the address is malformed
        self.setting = setting          # the job setting that holds the address
        self.token_setting = token_setting  # the job setting that holds its token (sent as a Bearer token), if any

    def headers(self, settings: dict[str, Any]) -> dict[str, str]:
        token = str(settings.get(self.token_setting) or "").strip() if self.token_setting else ""
        return {"Authorization": f"Bearer {token}"} if token else {}

    def base_url(self, settings: dict[str, Any]) -> str:
        return str(settings.get(self.setting) or "").strip().rstrip("/")

    def _error(self, exc: http.HttpError, url: str) -> str:
        if exc.status is None:
            why = tailscale.why_unreachable(url)
            # The Tailscale hint is a guess; the error itself says what actually failed.
            return f"Can't reach the {self.name}: {why}. ({exc})" if why else str(exc)
        try:
            error = json.loads(exc.body).get("error")
        except (ValueError, AttributeError):
            error = None
        return str(error) if error else f"the {self.name} answered: {exc}"

    def _request(self, settings: dict[str, Any], method: str, path: str, params: dict[str, Any] | None,
                 json_body: Any, fields, files, timeout: float) -> tuple[str, Any]:
        url = self.base_url(settings) + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        if files:
            return url, http.post_multipart(url, list(fields), list(files), headers=self.headers(settings),
                                            timeout=timeout)
        return url, http.request(method, url, json_body=json_body, headers=self.headers(settings), timeout=timeout)

    def call(self, settings: dict[str, Any], method: str, path: str, *, params: dict[str, Any] | None = None,
             json_body: Any = None, fields: list[tuple[str, str]] = (), files: list[tuple[str, str, bytes]] = (),
             timeout: float = 30) -> dict[str, Any]:
        """One request; ``files`` makes it a multipart upload. -> the JSON object the service answered."""
        try:
            _, data = self._request(settings, method, path, params, json_body, fields, files, timeout)
        except http.HttpError as exc:
            if files and _cut_off(exc):
                # The service answered (and hung up) while the file was still being sent, so its answer is lost:
                # usually it refused the upload, e.g. as too big for it (docs/DECISIONS.md).
                raise StepError(f"The {self.name} closed the connection while the file was being sent: it most "
                                f"likely refused the upload (too big for it?), or restarted. ({exc})") from None
            raise StepError(self._error(exc, self.base_url(settings) + path)) from None
        if not isinstance(data, dict):
            raise StepError(f"{self.base_url(settings)} didn't answer like the {self.name}. Check the service URL.")
        return data

    def send_file(self, settings: dict[str, Any], path: str, body: Any, *, params: dict[str, Any] | None = None,
                  content_type: str = "application/octet-stream", timeout: float = 300) -> dict[str, Any]:
        """POST one file as the raw request body, streamed: ``body`` is a sized file-like (see ``FileBody``), so a
        large video is never all in memory. -> the JSON object the service answered."""
        url = self.base_url(settings) + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        headers = {**self.headers(settings), "Content-Type": content_type, "Content-Length": str(len(body)),
                   "Accept": "application/json"}
        try:
            resp = http.send("POST", url, body=body, headers=headers, timeout=timeout)
        except http.HttpError as exc:
            if _cut_off(exc):
                raise StepError(f"The {self.name} closed the connection while the file was being sent: it most "
                                f"likely refused the upload (too big for it?), or restarted. ({exc})") from None
            raise StepError(self._error(exc, url)) from None
        if resp.status >= 400:
            body_text = resp.body.decode("utf-8", errors="replace")
            raise StepError(self._error(http.HttpError(f"HTTP {resp.status}", resp.status, body_text), url))
        data = resp.json()
        if not isinstance(data, dict):
            raise StepError(f"{self.base_url(settings)} didn't answer like the {self.name}. Check the service URL.")
        return data

    def fetch(self, settings: dict[str, Any], path: str, *, params: dict[str, Any] | None = None,
              timeout: float = 30) -> bytes:
        """A file the service serves (a photo, a page): its bytes. An error status or a network failure becomes a
        StepError, worded as for ``call``."""
        url = self.base_url(settings) + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        try:
            resp = http.send("GET", url, headers=self.headers(settings), timeout=timeout)
        except http.HttpError as exc:
            raise StepError(self._error(exc, url)) from None
        if resp.status >= 400:
            exc = http.HttpError(f"HTTP {resp.status}", resp.status, resp.body.decode("utf-8", errors="replace"))
            raise StepError(self._error(exc, url))
        return resp.body

    def url_problems(self, settings: dict[str, Any], phone_itself: bool = True) -> list[Problem]:
        """The address as entered: missing, without http(s)://, or (``phone_itself``) pointing at the phone."""
        url = self.base_url(settings)
        if not url:
            return [Problem(f"Set the {self.name} URL in this job's settings (the tune icon at the top).")]
        if not url.startswith(("http://", "https://")):
            return [Problem(f"the {self.name} URL must start with https:// (e.g. {self.example_url}).")]
        if phone_itself and tailscale.host_of(url) in ("localhost", "127.0.0.1"):
            return [Problem(f"the {self.name} URL points at the phone itself (localhost). "
                            "Use the workstation's Tailscale address.")]
        return []

    def check_url(self, settings: dict[str, Any]) -> None:
        """For a VALIDATE step: StepError when the address can't work (localhost is only warned about when the
        job opens)."""
        problems = self.url_problems(settings, phone_itself=False)
        if problems:
            raise StepError(problems[0].message)

    def health(self, settings: dict[str, Any],
               timeout: float = HEALTH_TIMEOUT) -> tuple[dict[str, Any] | None, list[Problem]]:
        """GET /api/health. -> (its answer, []) or (None, [the problem]). A definite failure blocks the job; a
        slow answer is only a warning: the job may still work, and its own requests report what goes wrong."""
        url = self.base_url(settings) + "/api/health"
        try:
            _, answer = self._request(settings, "GET", "/api/health", None, None, (), (), timeout)
        except http.HttpError as exc:
            if exc.timed_out:
                return None, [Problem(f"Couldn't confirm the {self.name} is up: it didn't answer within "
                                      f"{timeout:g} s. You can still run the job.", blocking=False, fix="recheck")]
            return None, [Problem(self._error(exc, url), fix="recheck")]
        if not isinstance(answer, dict):
            return None, [Problem(f"{self.base_url(settings)} didn't answer like the {self.name}. "
                                  "Check the service URL.", fix="recheck")]
        if answer.get("ok") is not True:
            return None, [Problem(f"the {self.name} isn't ready (its health check failed).", fix="recheck")]
        return answer, []


class FileBody:
    """A file read as it is sent (for :meth:`Service.send_file`): its size for Content-Length, and
    ``on_sent(bytes_sent)`` every ``report_every`` bytes for a progress bar."""

    def __init__(self, path: str, on_sent: Any = None, report_every: int = 512 * 1024):
        self.path = path
        self.size = os.path.getsize(path)
        self.on_sent = on_sent
        self.report_every = report_every
        self._file = open(path, "rb")  # noqa: SIM115: closed by close(), after the request
        self._reported = 0

    def __len__(self) -> int:
        return self.size

    def read(self, n: int = -1) -> bytes:
        out = self._file.read(n)
        sent = self._file.tell()
        if self.on_sent and out and (sent - self._reported >= self.report_every or sent == self.size):
            self._reported = sent
            self.on_sent(sent)
        return out

    def seek(self, offset: int, whence: int = 0) -> int:  # http.send rewinds it to retry on a stale connection
        self._reported = 0
        return self._file.seek(offset, whence)

    def close(self) -> None:
        self._file.close()

    def __enter__(self) -> "FileBody":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

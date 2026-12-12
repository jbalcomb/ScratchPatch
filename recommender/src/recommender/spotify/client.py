"""Spotify Web API client that stays well inside the limits.

Spotify publishes no fixed numbers for development-mode apps: the quota is a rolling
30-second window shared by every app on the developer account (July 2026), and a 429
carries Retry-After (sometimes with reason QUOTA_EXCEEDED). So this client:

  * sends at most one request per `min_interval` seconds (default 0.5 s);
  * on 429 waits Retry-After x 1.5 + 1 s, and gives up after a few in one call;
  * on 5xx and network errors backs off exponentially with jitter (6 tries, 5 min cap);
  * on 401 asks the token source for a fresh access token once, then stops the run.

The capture jobs make a handful of calls each (see capture.py), so a whole day of
polling is a few thousand requests at most.
"""

import json
import logging
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.spotify.com/v1"

log = logging.getLogger(__name__)


class SpotifyError(Exception):
    def __init__(self, status, message, path):
        super().__init__(f"{status} on {path}: {message}")
        self.status = status
        self.path = path


class AuthError(SpotifyError):
    """401 even with a fresh token, or the refresh token itself was refused. Sign in again."""


class Forbidden(SpotifyError):
    """403: a missing scope, a non-Premium account, or a user not on the app's allowlist."""


class NotFound(SpotifyError):
    pass


class RateLimited(SpotifyError):
    """Still 429 after waiting it out several times. Try again later."""


def urllib_transport(method, url, headers, body=None, timeout=30):
    """Send one request; return (status, lowercased headers, body bytes)."""
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, _lower(response.headers), response.read()
    except urllib.error.HTTPError as error:
        return error.code, _lower(error.headers), error.read()


def _lower(headers):
    return {k.lower(): v for k, v in headers.items()}


class Client:
    """`tokens` is any object with `access_token()` and `refresh()` (see auth.TokenStore)."""

    def __init__(self, tokens, *, min_interval=0.5, max_retries=6, max_429=4,
                 transport=urllib_transport, sleep=time.sleep, clock=time.monotonic):
        self.tokens = tokens
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.max_429 = max_429
        self.transport = transport
        self.sleep = sleep
        self.clock = clock
        self._last = None
        self.requests = 0
        # The capture loop and the boost button share one client (and one token refresh).
        self._lock = threading.RLock()

    def get(self, path, **params):
        """GET a path like '/me/top/tracks'. Returns parsed JSON, or None for 204 (nothing playing)."""
        query = {k: v for k, v in params.items() if v is not None}
        url = (path if path.startswith("http") else API + path)
        if query:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(query)
        return self._request("GET", url, path)

    def paged(self, path, *, limit=50, max_items=None, **params):
        """Yield every item of an offset-paged list (follows `next` links)."""
        page = self.get(path, limit=limit, **params)
        count = 0
        while page:
            for item in page.get("items", []):
                yield item
                count += 1
                if max_items and count >= max_items:
                    return
            if not page.get("next"):
                return
            page = self.get(page["next"])

    def _request(self, method, url, path):
        with self._lock:
            return self._request_locked(method, url, path)

    def _request_locked(self, method, url, path):
        refreshed = False
        attempts = 0
        throttled = 0
        while True:
            self._pace()
            headers = {"Authorization": f"Bearer {self.tokens.access_token()}",
                       "Accept": "application/json"}
            try:
                status, resp_headers, body = self.transport(method, url, headers)
            except (OSError, TimeoutError) as error:
                attempts += 1
                if attempts > self.max_retries:
                    raise
                self._backoff(attempts, f"network error {error}")
                continue
            self.requests += 1

            if status == 204:
                return None
            if 200 <= status < 300:
                return json.loads(body) if body else None
            message = _message(body)
            if status == 401:
                if refreshed:
                    raise AuthError(status, message, path)
                log.info("401 on %s; refreshing the access token", path)
                self.tokens.refresh()
                refreshed = True
                continue
            if status == 429:
                throttled += 1
                if throttled > self.max_429:
                    raise RateLimited(status, message, path)
                wait = float(resp_headers.get("retry-after", 5)) * 1.5 + 1
                log.warning("429 on %s (%s); waiting %.0f s", path, message, wait)
                self.sleep(wait)
                continue
            if status >= 500:
                attempts += 1
                if attempts > self.max_retries:
                    raise SpotifyError(status, message, path)
                self._backoff(attempts, f"{status} {message}")
                continue
            if status == 403:
                raise Forbidden(status, message, path)
            if status == 404:
                raise NotFound(status, message, path)
            raise SpotifyError(status, message, path)

    def _pace(self):
        now = self.clock()
        if self._last is not None:
            wait = self._last + self.min_interval - now
            if wait > 0:
                self.sleep(wait)
        self._last = self.clock()

    def _backoff(self, attempt, why):
        wait = min(300, 2 ** attempt) * (0.5 + random.random())
        log.warning("%s; retry %d in %.0f s", why, attempt, wait)
        self.sleep(wait)


def _message(body):
    try:
        data = json.loads(body)
    except (ValueError, TypeError):
        return (body or b"")[:200].decode("utf-8", "replace")
    error = data.get("error")
    if isinstance(error, dict):
        return error.get("message") or json.dumps(error)
    return data.get("error_description") or str(error or data)

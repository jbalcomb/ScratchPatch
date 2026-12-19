"""A small JSON-over-HTTP getter for the open music databases (Deezer, MusicBrainz).

Each host gets its own pace: MusicBrainz asks for at most one request a second and a User-Agent that
names the app, and answers 503 when a client goes faster (or when it's busy); Deezer allows 50 requests per
5 seconds, and says "too fast" (code 4) or "busy" (code 700) with HTTP 200 and an `error` object.

Retried, waiting Retry-After when given, else 5, 10, 20... seconds (max 2 minutes, 6 retries):
  * no answer: timeouts, connection refused or reset, TLS failures, a body cut short (IncompleteRead)
  * 408, 429 and 5xx
  * a 2xx whose body isn't JSON (a maintenance page)
  * Deezer's in-body quota and busy errors
Anything else (other 4xx) is a WebError at once; 404 is None. After the last retry it's a WebError too.
Callers catch WebError per song or artist, so one bad answer costs that item, not the run.

Base URLs can be pointed elsewhere (RECOMMENDER_DEEZER_API, RECOMMENDER_MUSICBRAINZ_API), which the
end-to-end failure run uses (tests/e2e/).
"""

import http.client
import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "ScratchPatch-recommender/0.1 ( https://github.com/jbalcomb/ScratchPatch )"

log = logging.getLogger(__name__)


class WebError(Exception):
    pass


NETWORK_ERRORS = (OSError, TimeoutError, http.client.HTTPException)  # OSError covers URLError, resets, TLS
RETRY_STATUS = {408, 429}
DEEZER_RETRY_CODES = {4, 700}  # "Quota limit exceeded", "Service busy"


def urllib_transport(url, headers, timeout=30):
    """GET one URL; return (status, body bytes, Retry-After seconds or None)."""
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read(), None
    except urllib.error.HTTPError as error:
        return error.code, error.read(), _seconds(error.headers.get("Retry-After"))


def _seconds(value):
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return None


class Web:
    def __init__(self, base, *, min_interval=1.0, transport=urllib_transport, sleep=time.sleep,
                 clock=time.monotonic, max_retries=6, retry_codes=()):
        self.base = base
        self.retry_codes = set(retry_codes)
        self.min_interval = min_interval
        self.transport = transport
        self.sleep = sleep
        self.clock = clock
        self.max_retries = max_retries
        self._last = None
        self.requests = 0

    def get(self, path, **params):
        """Parsed JSON for base + path, or None for 404."""
        url = self.base + urllib.parse.quote(path, safe="/:")
        if params:
            url += "?" + urllib.parse.urlencode(params)
        for attempt in range(1, self.max_retries + 2):
            self._pace()
            retry_after = None
            try:
                answer = self.transport(url, {"User-Agent": USER_AGENT, "Accept": "application/json"})
                status, body = answer[0], answer[1]
                retry_after = answer[2] if len(answer) > 2 else None
            except NETWORK_ERRORS as error:
                status, body = None, f"{type(error).__name__}: {error}".encode()
            self.requests += 1
            problem = None
            if status is not None and 200 <= status < 300:
                try:
                    data = json.loads(body) if body else None
                except ValueError:
                    problem = "an answer that isn't JSON"
                else:
                    code = (data.get("error") or {}).get("code") if isinstance(data, dict) and \
                        isinstance(data.get("error"), dict) else None
                    if code in self.retry_codes:
                        problem = f"busy/quota error {code}"
                    else:
                        return data
            elif status == 404:
                return None
            elif status is None or status in RETRY_STATUS or status >= 500:
                problem = status or f"network error ({body[:120].decode(errors='replace')})"
            else:
                raise WebError(f"{status} on {url}: {body[:200]!r}")
            if attempt > self.max_retries:
                break
            wait = min(120, retry_after if retry_after is not None else 5 * 2 ** (attempt - 1))
            log.warning("%s on %s; retry in %d s", problem, url, wait)
            self.sleep(wait)
        raise WebError(f"gave up on {url} after {self.max_retries} retries (last: {problem})")

    def _pace(self):
        now = self.clock()
        if self._last is not None and self._last + self.min_interval > now:
            self.sleep(self._last + self.min_interval - now)
        self._last = self.clock()


def deezer(**kwargs):
    return Web(os.environ.get("RECOMMENDER_DEEZER_API", "https://api.deezer.com"), min_interval=0.15,
               retry_codes=DEEZER_RETRY_CODES, **kwargs)


def musicbrainz(**kwargs):
    return Web(os.environ.get("RECOMMENDER_MUSICBRAINZ_API", "https://musicbrainz.org/ws/2"), min_interval=1.5,
               **kwargs)

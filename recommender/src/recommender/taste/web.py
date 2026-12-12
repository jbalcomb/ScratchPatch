"""A small JSON-over-HTTP getter for the open music databases (Deezer, MusicBrainz).

Each host gets its own pace: MusicBrainz asks for at most one request a second and a User-Agent that
names the app; Deezer allows 50 requests per 5 seconds. 429 and 5xx are retried with backoff.
"""

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "ScratchPatch-recommender/0.1 ( https://github.com/jbalcomb/ScratchPatch )"

log = logging.getLogger(__name__)


class WebError(Exception):
    pass


def urllib_transport(url, headers, timeout=30):
    """GET one URL; return (status, body bytes)."""
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


class Web:
    def __init__(self, base, *, min_interval=1.0, transport=urllib_transport, sleep=time.sleep,
                 clock=time.monotonic, max_retries=5):
        self.base = base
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
            try:
                status, body = self.transport(url, {"User-Agent": USER_AGENT, "Accept": "application/json"})
            except (OSError, TimeoutError) as error:
                status, body = None, str(error).encode()
            self.requests += 1
            if status is not None and 200 <= status < 300:
                return json.loads(body) if body else None
            if status == 404:
                return None
            if status in (None, 429, 503) or (status or 0) >= 500:
                if attempt > self.max_retries:
                    break
                wait = min(120, 2 ** attempt)
                log.warning("%s on %s; retry in %d s", status or "network error", url, wait)
                self.sleep(wait)
                continue
            raise WebError(f"{status} on {url}: {body[:200]!r}")
        raise WebError(f"gave up on {url} after {self.max_retries} retries")

    def _pace(self):
        now = self.clock()
        if self._last is not None and self._last + self.min_interval > now:
            self.sleep(self._last + self.min_interval - now)
        self._last = self.clock()


def deezer(**kwargs):
    return Web("https://api.deezer.com", min_interval=0.15, **kwargs)


def musicbrainz(**kwargs):
    return Web("https://musicbrainz.org/ws/2", min_interval=1.1, **kwargs)

"""Signing in to Spotify: Authorization Code with PKCE, so the app needs no client secret.

`login()` prints a URL to open in a browser. After you approve, Spotify sends the browser
to the redirect URI (default http://127.0.0.1:8899/callback). If that browser runs on the
same machine, the small one-shot server here catches the code. If it doesn't (you opened
the link on another PC), the page fails to load: copy its whole address from the address
bar and paste it at the prompt. Either way works.

The tokens are kept in a JSON file readable only by you. The access token lasts an hour
and is refreshed automatically. Since mid-2026 a refresh token stops working six months
after the original sign-in, however often it's used, so `status` warns when that's near
and the fix is simply to run `login` again.
"""

import base64
import hashlib
import http.server
import json
import logging
import os
import queue
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
DEFAULT_REDIRECT = "http://127.0.0.1:8899/callback"
REFRESH_TOKEN_LIFETIME = 182 * 86400  # six months from the original sign-in

# Read scopes for the capture, plus the playlist-write scopes step 2 will need, so that
# writing recommendation playlists later doesn't mean signing in again.
SCOPES = [
    "user-read-recently-played",
    "user-top-read",
    "user-read-playback-state",
    "user-read-currently-playing",
    "user-library-read",
    "user-follow-read",
    "playlist-read-private",
    "playlist-read-collaborative",
    "playlist-modify-private",
    "playlist-modify-public",
]

log = logging.getLogger(__name__)


class SignInError(Exception):
    pass


def pkce_pair():
    verifier = secrets.token_urlsafe(64)[:128]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorize_url(client_id, redirect_uri, challenge, state, scopes=SCOPES):
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "state": state,
        "scope": " ".join(scopes),
    })


def parse_redirect(url, state):
    """Pull the code out of the redirect address, checking state. Raises SignInError."""
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url.strip()).query)
    if "error" in query:
        raise SignInError(f"Spotify said: {query['error'][0]}")
    if query.get("state", [None])[0] != state:
        raise SignInError("That address doesn't belong to this sign-in (state mismatch). Run login again.")
    if "code" not in query:
        raise SignInError("No code in that address. Paste the whole address from the address bar.")
    return query["code"][0]


def post_form(url, fields, timeout=30):
    data = urllib.parse.urlencode(fields).encode()
    request = urllib.request.Request(url, data=data, method="POST",
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        body = error.read()
        try:
            return error.code, json.loads(body)
        except ValueError:
            return error.code, {"error": body[:200].decode("utf-8", "replace")}


class TokenStore:
    """Holds the tokens in `path` (mode 600) and refreshes the access token when needed."""

    def __init__(self, path, client_id, *, post=post_form, clock=time.time):
        self.path = Path(path)
        self.client_id = client_id
        self.post = post
        self.clock = clock
        self.data = json.loads(self.path.read_text()) if self.path.exists() else None

    def signed_in(self):
        return bool(self.data and self.data.get("refresh_token"))

    def access_token(self):
        if not self.signed_in():
            raise SignInError(f"Not signed in to Spotify (no tokens in {self.path}). Run: login")
        if self.clock() > self.data.get("expires_at", 0) - 60:
            self.refresh()
        return self.data["access_token"]

    def refresh(self):
        from .client import AuthError
        status, reply = self.post(TOKEN_URL, {
            "grant_type": "refresh_token",
            "refresh_token": self.data["refresh_token"],
            "client_id": self.client_id,
        })
        if status != 200:
            raise AuthError(status, f"{reply.get('error')}: {reply.get('error_description', '')}. "
                                    "The sign-in has expired or was revoked. Run: login", "token refresh")
        self._save(reply, keep_signed_in_at=True)

    def exchange(self, code, verifier, redirect_uri):
        status, reply = self.post(TOKEN_URL, {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": self.client_id,
            "code_verifier": verifier,
        })
        if status != 200:
            raise SignInError(f"Spotify refused the code: {reply.get('error')} {reply.get('error_description', '')}")
        self._save(reply, keep_signed_in_at=False)

    def days_left(self):
        """Days until the refresh token's six months run out (None if not signed in)."""
        if not self.signed_in():
            return None
        return (self.data["signed_in_at"] + REFRESH_TOKEN_LIFETIME - self.clock()) / 86400

    def _save(self, reply, keep_signed_in_at):
        now = self.clock()
        old = self.data or {}
        self.data = {
            "access_token": reply["access_token"],
            # Spotify may or may not send a new refresh token; keep the old one if not.
            "refresh_token": reply.get("refresh_token") or old.get("refresh_token"),
            "expires_at": now + int(reply.get("expires_in", 3600)),
            "scope": reply.get("scope", old.get("scope", "")),
            "signed_in_at": old.get("signed_in_at", now) if keep_signed_in_at else now,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.data, f)
        os.replace(tmp, self.path)


def login(tokens, redirect_uri=DEFAULT_REDIRECT, *, read_line=input, out=print, listen=True):
    """Interactive sign-in. Returns the granted scopes."""
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    url = authorize_url(tokens.client_id, redirect_uri, challenge, state)
    answers = queue.Queue()

    server = _start_callback_server(redirect_uri, answers) if listen else None
    out("Open this link in a browser and approve access:\n\n" + url + "\n")
    out("If the browser is on this machine, that's all. Otherwise the page after approving won't load:\n"
        "copy its whole address and paste it here, then press Enter.")
    threading.Thread(target=lambda: answers.put(_safe_read(read_line)), daemon=True).start()
    try:
        while True:
            answer = answers.get()
            if answer is None:
                continue  # stdin closed; keep waiting for the browser
            try:
                code = parse_redirect(answer, state)
                break
            except SignInError as error:
                out(f"{error}")
                if server is None:
                    raise
    finally:
        if server:
            server.shutdown()
    tokens.exchange(code, verifier, redirect_uri)
    return tokens.data["scope"]


def _safe_read(read_line):
    try:
        return read_line("> ")
    except EOFError:
        return None


def _start_callback_server(redirect_uri, answers):
    parsed = urllib.parse.urlparse(redirect_uri)
    if parsed.hostname not in ("127.0.0.1", "localhost", "[::1]", "::1"):
        return None

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if not self.path.startswith(parsed.path):
                self.send_response(404)
                self.end_headers()
                return
            answers.put(f"{redirect_uri.split('?')[0]}?{urllib.parse.urlparse(self.path).query}")
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Signed in. You can close this tab and go back to the terminal.")

        def log_message(self, *args):
            pass

    try:
        server = http.server.HTTPServer((parsed.hostname, parsed.port or 80), Handler)
    except OSError as error:
        log.warning("Can't listen on %s (%s); paste the address instead.", redirect_uri, error)
        return None
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server

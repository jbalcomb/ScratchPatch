"""Copies of the lists in Google Drive, so they can be read from anywhere (and by Claude, through its Drive
connector): `Recommender/playlists/<list name>.tsv`.

Sign-in is Google's device flow with TaskDeck's own OAuth client ("TaskDeck Phone", type TVs and Limited
Input devices) and only the `drive.file` permission: this can create folders and files and see only what it
created, nothing else in the Drive. `python -m recommender drive login` prints a code to enter at
google.com/device on any device; the tokens go to a JSON file readable only by you.

  GOOGLE_DRIVE_CLIENT_ID, GOOGLE_DRIVE_CLIENT_SECRET   TaskDeck's client (~/.config/secrets.env)
  GOOGLE_DRIVE_TOKEN_FILE   default ~/.config/recommender/google-drive-token.json
  RECOMMENDER_DRIVE_FOLDER  default Recommender/playlists
"""

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

DEVICE_CODE_URL = "https://oauth2.googleapis.com/device/code"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER = "application/vnd.google-apps.folder"

log = logging.getLogger(__name__)


class DriveError(Exception):
    pass


def _env(name):
    """A setting, without the spaces or quotes a pasted line can carry."""
    return os.environ.get(name, "").strip().strip("'\"").strip()


def settings():
    home = Path.home()
    return {"client_id": _env("GOOGLE_DRIVE_CLIENT_ID"),
            "client_secret": _env("GOOGLE_DRIVE_CLIENT_SECRET"),
            "token_file": Path(os.environ.get("GOOGLE_DRIVE_TOKEN_FILE",
                                              home / ".config" / "recommender" / "google-drive-token.json")),
            "folder": os.environ.get("RECOMMENDER_DRIVE_FOLDER", "Recommender/playlists").strip("/ ")}


def _call(method, url, *, form=None, body=None, headers=None, timeout=60):
    data = urllib.parse.urlencode(form).encode() if form is not None else body
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            return error.code, json.loads(raw)
        except ValueError:
            return error.code, {"error": raw.decode(errors="replace")[:200]}
    except (urllib.error.URLError, OSError) as error:
        raise DriveError(f"can't reach Google: {getattr(error, 'reason', error)}") from None


def _message(data):
    err = data.get("error")
    if isinstance(err, dict):
        return err.get("message") or str(err)
    return f"{err}: {data.get('error_description', '')}".strip(": ") if err else str(data)[:200]


class Tokens:
    """The refresh token on disk, and an access token refreshed when it runs out."""

    def __init__(self, client_id, client_secret, path):
        self.client_id, self.client_secret, self.path = client_id, client_secret, Path(path)
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}

    def signed_in(self):
        return bool(self.data.get("refresh_token"))

    def save(self):
        tmp = self.path.with_suffix(".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(self.data, indent=2))
            os.chmod(tmp, 0o600)
            tmp.replace(self.path)
        except PermissionError:
            raise DriveError(f"can't write {self.path}: its folder isn't writable by user {os.getuid()} (in Docker "
                             "it's ~/.config/recommender on the workstation; Docker makes it as root when it's "
                             "missing). Fix: sudo chown -R $(id -u):$(id -g) ~/.config/recommender") from None

    def login(self, say=print, sleep=time.sleep):
        if not (self.client_id and self.client_secret):
            raise DriveError("GOOGLE_DRIVE_CLIENT_ID and GOOGLE_DRIVE_CLIENT_SECRET aren't set (README).")
        status, code = _call("POST", DEVICE_CODE_URL, form={"client_id": self.client_id, "scope": SCOPE})
        if status != 200:
            hint = (f" GOOGLE_DRIVE_CLIENT_ID is {self.client_id!r} here: it should be the TaskDeck Phone client's "
                    "ID, ending in .apps.googleusercontent.com." if code.get("error") == "invalid_client" else "")
            raise DriveError(f"Google refused the sign-in: {_message(code)}.{hint}")
        url = code.get("verification_url") or code.get("verification_uri") or "https://www.google.com/device"
        say(f"On any device, open {url} and enter the code {code['user_code']}")
        interval, deadline = int(code.get("interval", 5)), time.monotonic() + int(code.get("expires_in", 1800))
        while time.monotonic() < deadline:
            sleep(interval)
            status, data = _call("POST", TOKEN_URL, form={
                "client_id": self.client_id, "client_secret": self.client_secret, "device_code": code["device_code"],
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code"})
            if status == 200:
                self.data = {"refresh_token": data["refresh_token"], "access_token": data["access_token"],
                             "expires_at": time.time() + int(data.get("expires_in", 3600)) - 60,
                             "signed_in_at": time.time()}
                self.save()
                return
            error = data.get("error")
            if error == "slow_down":
                interval += 5
            elif error != "authorization_pending":
                raise DriveError(f"sign-in failed: {_message(data)}")
        raise DriveError("the code ran out before it was entered; run login again")

    def access_token(self):
        if not self.signed_in():
            raise DriveError("not signed in to Google Drive (python -m recommender drive login)")
        if self.data.get("access_token") and self.data.get("expires_at", 0) > time.time():
            return self.data["access_token"]
        status, data = _call("POST", TOKEN_URL, form={
            "client_id": self.client_id, "client_secret": self.client_secret,
            "refresh_token": self.data["refresh_token"], "grant_type": "refresh_token"})
        if status != 200:
            raise DriveError(f"Google no longer accepts the sign-in ({_message(data)}): "
                             "run python -m recommender drive login again")
        self.data.update(access_token=data["access_token"], expires_at=time.time() + int(data.get("expires_in", 3600)) - 60)
        self.save()
        return self.data["access_token"]


class Drive:
    def __init__(self, tokens, folder="Recommender/playlists"):
        self.tokens = tokens
        self.folder_path = [part for part in folder.split("/") if part]
        self._folder_id = None

    def _api(self, method, url, **kw):
        headers = {"Authorization": f"Bearer {self.tokens.access_token()}", **kw.pop("headers", {})}
        status, data = _call(method, url, headers=headers, **kw)
        if status >= 400:
            raise DriveError(f"Google Drive: {_message(data)}")
        return data

    def _find(self, name, parent, mime=None):
        q = [f"name = '{name.replace(chr(92), chr(92) * 2).replace(chr(39), chr(92) + chr(39))}'",
             "trashed = false", f"'{parent}' in parents"]
        if mime:
            q.append(f"mimeType = '{mime}'")
        params = urllib.parse.urlencode({"q": " and ".join(q), "fields": "files(id,webViewLink)", "spaces": "drive"})
        files = self._api("GET", f"{API}/files?{params}").get("files") or []
        return files[0] if files else None

    def folder(self):
        """The folder's id, made (with its parents) the first time. Only folders this app made are seen."""
        if self._folder_id:
            return self._folder_id
        parent = "root"
        for name in self.folder_path:
            found = self._find(name, parent, FOLDER)
            if not found:
                found = self._api("POST", f"{API}/files?fields=id", body=json.dumps(
                    {"name": name, "mimeType": FOLDER, "parents": [parent]}).encode(),
                    headers={"Content-Type": "application/json"})
            parent = found["id"]
        self._folder_id = parent
        return parent

    def folder_link(self):
        return f"https://drive.google.com/drive/folders/{self.folder()}"

    def put_tsv(self, name, text):
        """Upload name (e.g. "Road Trip Mix.tsv") into the folder, replacing the file of that name this app put
        there before. -> its link."""
        folder = self.folder()
        existing = self._find(name, folder)
        boundary = uuid.uuid4().hex
        meta = {"name": name} if existing else {"name": name, "parents": [folder], "mimeType": "text/tab-separated-values"}
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
                f"--{boundary}\r\nContent-Type: text/tab-separated-values; charset=UTF-8\r\n\r\n").encode() + text.encode("utf-8") \
            + f"\r\n--{boundary}--\r\n".encode()
        headers = {"Content-Type": f"multipart/related; boundary={boundary}"}
        if existing:
            data = self._api("PATCH", f"{UPLOAD}/{existing['id']}?uploadType=multipart&fields=id,webViewLink",
                             body=body, headers=headers)
        else:
            data = self._api("POST", f"{UPLOAD}?uploadType=multipart&fields=id,webViewLink", body=body, headers=headers)
        return data.get("webViewLink") or f"https://drive.google.com/file/d/{data['id']}/view"


def from_env():
    """A Drive for the lists, or None when it isn't set up (no client or not signed in)."""
    s = settings()
    if not (s["client_id"] and s["client_secret"]):
        return None
    tokens = Tokens(s["client_id"], s["client_secret"], s["token_file"])
    return Drive(tokens, s["folder"]) if tokens.signed_in() else None


def tsv_name(list_name):
    name = "".join("_" if c in '\\/:*?"<>|' or ord(c) < 32 else c for c in str(list_name)).strip(" .")[:100]
    return f"{name or 'list'}.tsv"


def cli(command, files=()):
    s = settings()
    tokens = Tokens(s["client_id"], s["client_secret"], s["token_file"])
    if command == "login":
        tokens.login()
        drive = Drive(tokens, s["folder"])
        print(f"Signed in. Lists go to {s['folder']}: {drive.folder_link()}")
        return 0
    if command == "status":
        print(f"Client ID: {s['client_id'] or '(not set)'}; client secret: "
              f"{'set, ' + str(len(s['client_secret'])) + ' characters' if s['client_secret'] else '(not set)'}")
        if not (s["client_id"] and s["client_secret"]):
            print("Not set up: GOOGLE_DRIVE_CLIENT_ID / GOOGLE_DRIVE_CLIENT_SECRET aren't set.")
        elif not tokens.signed_in():
            print(f"Not signed in (no tokens in {s['token_file']}): python -m recommender drive login")
        else:
            print(f"Signed in; lists go to {s['folder']}: {Drive(tokens, s['folder']).folder_link()}")
        return 0
    if command == "upload":
        drive = Drive(tokens, s["folder"])
        for path in files:
            path = Path(path)
            print(f"{path.name}: {drive.put_tsv(path.name, path.read_text(encoding='utf-8'))}")
        return 0
    return 2

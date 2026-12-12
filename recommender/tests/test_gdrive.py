import json

from recommender import gdrive


def test_tsv_name():
    assert gdrive.tsv_name('Road Trip: "Best"') == "Road Trip_ _Best_.tsv"
    assert gdrive.tsv_name("...") == "list.tsv"


class FakeGoogle:
    """Stands in for gdrive._call: folders and files by name, as drive.file sees them."""

    def __init__(self):
        self.calls, self.items, self.n = [], {}, 0

    def __call__(self, method, url, *, form=None, body=None, headers=None, timeout=60):
        self.calls.append((method, url.split("?")[0]))
        if url.startswith(gdrive.TOKEN_URL):
            return 200, {"access_token": "at", "expires_in": 3600}
        if method == "GET":
            q = __import__("urllib.parse").parse.parse_qs(url.split("?", 1)[1])["q"][0]
            name = q.split("name = '", 1)[1].split("'", 1)[0]
            parent = q.split("' in parents")[0].rsplit("'", 1)[1]
            found = [{"id": i, "webViewLink": f"link/{i}"} for i, (n, p) in self.items.items() if (n, p) == (name, parent)]
            return 200, {"files": found}
        if method == "POST" and url.startswith(gdrive.API):
            meta = json.loads(body)
            self.n += 1
            self.items[f"f{self.n}"] = (meta["name"], meta["parents"][0])
            return 200, {"id": f"f{self.n}"}
        if url.startswith(gdrive.UPLOAD):
            if method == "POST":
                meta = json.loads(body.split(b"\r\n\r\n", 1)[1].split(b"\r\n", 1)[0])
                self.n += 1
                self.items[f"f{self.n}"] = (meta["name"], meta["parents"][0])
                return 200, {"id": f"f{self.n}", "webViewLink": f"link/f{self.n}"}
            file_id = url.split("?")[0].rsplit("/", 1)[1]
            return 200, {"id": file_id, "webViewLink": f"link/{file_id}"}
        return 404, {"error": "?"}


def test_put_tsv_makes_the_folders_once_and_replaces_a_file_of_the_same_name(tmp_path, monkeypatch):
    google = FakeGoogle()
    monkeypatch.setattr(gdrive, "_call", google)
    tokens = gdrive.Tokens("id", "secret", tmp_path / "t.json")
    tokens.data = {"refresh_token": "rt"}
    drive = gdrive.Drive(tokens, "Recommender/playlists")
    first = drive.put_tsv("Mix.tsv", "position\ttitle\n1\tA\n")
    again = drive.put_tsv("Mix.tsv", "position\ttitle\n1\tB\n")
    assert first == again == "link/f3"
    assert sorted(google.items.values()) == [("Mix.tsv", "f2"), ("Recommender", "root"), ("playlists", "f1")]
    assert ("PATCH", f"{gdrive.UPLOAD}/f3") in google.calls
    assert json.loads((tmp_path / "t.json").read_text())["access_token"] == "at"


def test_from_env_is_off_until_signed_in(tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_DRIVE_CLIENT_ID", "id")
    monkeypatch.setenv("GOOGLE_DRIVE_CLIENT_SECRET", "s")
    monkeypatch.setenv("GOOGLE_DRIVE_TOKEN_FILE", str(tmp_path / "t.json"))
    assert gdrive.from_env() is None
    (tmp_path / "t.json").write_text(json.dumps({"refresh_token": "rt"}))
    assert isinstance(gdrive.from_env(), gdrive.Drive)


def test_settings_drop_quotes_and_spaces(monkeypatch):
    monkeypatch.setenv("GOOGLE_DRIVE_CLIENT_ID", ' "abc.apps.googleusercontent.com"\r')
    monkeypatch.setenv("GOOGLE_DRIVE_CLIENT_SECRET", "'s3'")
    s = gdrive.settings()
    assert (s["client_id"], s["client_secret"]) == ("abc.apps.googleusercontent.com", "s3")


def test_invalid_client_names_the_id_used(tmp_path, monkeypatch):
    monkeypatch.setattr(gdrive, "_call", lambda *a, **k: (401, {"error": "invalid_client",
                                                               "error_description": "The OAuth client was not found."}))
    tokens = gdrive.Tokens("paste-client-id", "x", tmp_path / "t.json")
    import pytest
    with pytest.raises(gdrive.DriveError, match="'paste-client-id' here"):
        tokens.login(say=lambda *_: None)

import os
import stat
import urllib.parse

import pytest

from recommender.spotify import auth


def test_authorize_url_has_pkce_and_scopes():
    verifier, challenge = auth.pkce_pair()
    assert 43 <= len(verifier) <= 128
    url = auth.authorize_url("cid", auth.DEFAULT_REDIRECT, challenge, "st")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    assert q["code_challenge_method"] == ["S256"] and q["client_id"] == ["cid"]
    assert "user-read-recently-played" in q["scope"][0].split()


def test_parse_redirect_checks_state():
    assert auth.parse_redirect("http://127.0.0.1:8899/callback?code=abc&state=st", "st") == "abc"
    with pytest.raises(auth.SignInError, match="state"):
        auth.parse_redirect("http://127.0.0.1:8899/callback?code=abc&state=other", "st")
    with pytest.raises(auth.SignInError, match="access_denied"):
        auth.parse_redirect("http://127.0.0.1:8899/callback?error=access_denied&state=st", "st")


def test_token_store_saves_private_and_refreshes(tmp_path):
    now = [1_000_000.0]
    posts = []

    def post(url, fields):
        posts.append(fields)
        if fields["grant_type"] == "authorization_code":
            return 200, {"access_token": "a1", "refresh_token": "r1", "expires_in": 3600, "scope": "s"}
        return 200, {"access_token": "a2", "expires_in": 3600}  # no new refresh token

    path = tmp_path / "tok.json"
    store = auth.TokenStore(path, "cid", post=post, clock=lambda: now[0])
    store.exchange("code", "verifier", auth.DEFAULT_REDIRECT)
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert store.access_token() == "a1"

    now[0] += 3600
    assert store.access_token() == "a2"
    reloaded = auth.TokenStore(path, "cid", post=post, clock=lambda: now[0])
    assert reloaded.data["refresh_token"] == "r1"          # kept
    assert reloaded.data["signed_in_at"] == 1_000_000.0    # refresh doesn't reset the six months
    assert 181 < reloaded.days_left() < 182


def test_login_with_pasted_address(tmp_path):
    def post(url, fields):
        assert fields["code"] == "xyz" and fields["code_verifier"]
        return 200, {"access_token": "a", "refresh_token": "r", "expires_in": 3600, "scope": "s"}

    store = auth.TokenStore(tmp_path / "t.json", "cid", post=post)
    shown = []

    def read_line(_prompt):
        url = next(line for line in shown if line.startswith("Open"))
        state = urllib.parse.parse_qs(urllib.parse.urlparse(url.split("\n\n")[1]).query)["state"][0]
        return f"http://127.0.0.1:8899/callback?code=xyz&state={state}"

    assert auth.login(store, read_line=read_line, out=shown.append, listen=False) == "s"
    assert store.signed_in()


def test_not_signed_in(tmp_path):
    with pytest.raises(auth.SignInError, match="login"):
        auth.TokenStore(tmp_path / "none.json", "cid").access_token()

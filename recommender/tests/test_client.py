import json

import pytest

from recommender.spotify.client import AuthError, Client, Forbidden, RateLimited


class Tokens:
    def __init__(self):
        self.token = "old"
        self.refreshes = 0

    def access_token(self):
        return self.token

    def refresh(self):
        self.refreshes += 1
        self.token = "new"


def make(responses):
    sent = []
    sleeps = []

    def transport(method, url, headers, body=None):
        sent.append((url, headers["Authorization"]))
        status, hdrs, payload = responses.pop(0)
        return status, hdrs, json.dumps(payload).encode() if payload is not None else b""

    client = Client(Tokens(), transport=transport, sleep=sleeps.append, clock=lambda: 0.0)
    return client, sent, sleeps


def test_get_builds_query_and_parses():
    client, sent, _ = make([(200, {}, {"ok": 1})])
    assert client.get("/me/top/tracks", time_range="short_term", after=None) == {"ok": 1}
    assert sent[0][0] == "https://api.spotify.com/v1/me/top/tracks?time_range=short_term"


def test_204_is_none():
    client, _, _ = make([(204, {}, None)])
    assert client.get("/me/player") is None


def test_401_refreshes_once_then_retries():
    client, sent, _ = make([(401, {}, {"error": {"message": "expired"}}), (200, {}, {"id": "me"})])
    assert client.get("/me") == {"id": "me"}
    assert [auth for _, auth in sent] == ["Bearer old", "Bearer new"]


def test_second_401_raises():
    client, _, _ = make([(401, {}, {}), (401, {}, {})])
    with pytest.raises(AuthError):
        client.get("/me")


def test_429_waits_retry_after():
    client, _, sleeps = make([(429, {"retry-after": "4"}, {}), (200, {}, {"a": 1})])
    assert client.get("/me") == {"a": 1}
    assert 7.0 in sleeps


def test_too_many_429_gives_up():
    client, _, _ = make([(429, {"retry-after": "1"}, {})] * 6)
    with pytest.raises(RateLimited):
        client.get("/me")


def test_403_raises_forbidden():
    client, _, _ = make([(403, {}, {"error": {"message": "Insufficient client scope"}})])
    with pytest.raises(Forbidden, match="scope"):
        client.get("/me/player")


def test_paged_follows_next():
    client, _, _ = make([
        (200, {}, {"items": [1, 2], "next": "https://api.spotify.com/v1/me/tracks?offset=2&limit=2"}),
        (200, {}, {"items": [3], "next": None}),
    ])
    assert list(client.paged("/me/tracks", limit=2)) == [1, 2, 3]

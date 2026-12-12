"""Made-up Spotify objects only. Never commit real exports or API responses."""


def track(n, duration_ms=200_000):
    return {"type": "track", "uri": f"spotify:track:t{n}", "id": f"t{n}", "name": f"Song {n}",
            "duration_ms": duration_ms, "explicit": False,
            "artists": [{"uri": f"spotify:artist:a{n}", "name": f"Artist {n}"}],
            "album": {"uri": f"spotify:album:b{n}", "name": f"Album {n}", "release_date": "2020-01-01"}}


def player(n, progress_ms, device="d1", playing=True, duration_ms=200_000):
    return {"is_playing": playing, "progress_ms": progress_ms, "shuffle_state": False, "repeat_state": "off",
            "device": {"id": device, "name": f"Device {device}", "type": "Smartphone", "volume_percent": 80},
            "context": {"uri": "spotify:playlist:p1"}, "item": track(n, duration_ms)}


class FakeClient:
    """Answers get() from a dict of path -> response (or a list of responses, used in order)."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, path, **params):
        self.calls.append((path, params))
        answer = self.routes[path]
        if isinstance(answer, list):
            return answer.pop(0)
        return answer(params) if callable(answer) else answer

    def paged(self, path, *, limit=50, max_items=None, **params):
        page = self.get(path, **params)
        items = page["items"] if isinstance(page, dict) else page
        return iter(items[:max_items] if max_items else items)

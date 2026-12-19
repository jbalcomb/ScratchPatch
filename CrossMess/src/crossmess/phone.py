"""Phone output: a readable copy of chosen channels, sent to an ntfy server the phone's ntfy app follows.

Device agents get the signed envelope and check it themselves. A phone running only the ntfy app
can't, so for the channels listed here the gateway also posts a plain notification after
screening: a title, the text, and at most one link the notification opens when tapped. The phone
trusts this gateway and that ntfy server instead of checking a signature, so only route channels
whose senders you'd accept that for.

Rules, all fixed here and in phone.toml, never in the message:
  - The title is the first line when the text has more than one, else the channel name.
  - A tap opens a link only if it is https, its host is in the channel's link_hosts, and screening
    left no label that makes a link unsafe (url_*, secret, ai_*). Any other link stays as text.
  - Text that looks like a secret is never sent; the notification says it was held back.
  - The sender's name and kind are always shown, so a message can't pass itself off as another's.

phone.toml (in the config folder):

    ntfy = "http://127.0.0.1:8180"            # the ntfy server the phone follows
    token_file = ""                           # file with an ntfy token, if that server needs one

    [channels.flows]
    topic = "crossmess-flows"
    link_hosts = ["docs.google.com"]
    priority = 3                              # 1-5, ntfy's scale
"""

from __future__ import annotations

import json
import re
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from crossmess.envelope import Envelope
from crossmess.ntfy import PublishFailed, Publisher

TITLE_CHARS = 120
MESSAGE_CHARS = 1500
TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
HOST = re.compile(r"^[a-z0-9.-]+$")
LINK = re.compile(r"https://[^\s<>\"']+")
# Screening labels that mean "don't make anything in this message tappable".
NO_LINK_LABELS = frozenset({"url_not_https", "url_idn", "url_mixed_script", "url_userinfo",
                            "secret", "ai_injection", "ai_suspicious"})
TEXT_TYPES = frozenset({"text/plain", "text/uri-list"})


class PhoneConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Route:
    topic: str
    link_hosts: frozenset[str]
    priority: int = 3


@dataclass(frozen=True)
class PhoneConfig:
    ntfy: str
    token: str | None
    routes: dict[str, Route]

    @classmethod
    def load(cls, path: Path) -> PhoneConfig:
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise PhoneConfigError(f"{path}: {error}") from error
        ntfy = data.get("ntfy")
        if not isinstance(ntfy, str) or urlsplit(ntfy).scheme not in ("http", "https"):
            raise PhoneConfigError(f"{path}: ntfy must be an http(s) URL")
        token = None
        if data.get("token_file"):
            token_path = path.parent / data["token_file"]
            try:
                token = token_path.read_text(encoding="utf-8").strip() or None
            except OSError as error:
                raise PhoneConfigError(f"{path}: token_file: {error}") from error
        routes = {}
        for channel, table in (data.get("channels") or {}).items():
            topic = table.get("topic", "")
            if not TOPIC.match(topic):
                raise PhoneConfigError(f"{path}: channels.{channel}.topic must be 1-64 letters, digits, - or _")
            hosts = table.get("link_hosts", [])
            if not isinstance(hosts, list) or not all(isinstance(h, str) and HOST.match(h) for h in hosts):
                raise PhoneConfigError(f"{path}: channels.{channel}.link_hosts must be a list of lowercase host names")
            priority = table.get("priority", 3)
            if priority not in (1, 2, 3, 4, 5):
                raise PhoneConfigError(f"{path}: channels.{channel}.priority must be 1-5")
            routes[channel] = Route(topic, frozenset(hosts), priority)
        if not routes:
            raise PhoneConfigError(f"{path}: no [channels.<name>] tables")
        return cls(ntfy.rstrip("/"), token, routes)


def tap_link(body: str, labels: frozenset[str] | set[str], link_hosts: frozenset[str]) -> str | None:
    """The one link a tap may open, or None."""
    if labels & NO_LINK_LABELS:
        return None
    for match in LINK.finditer(body):
        url = match.group(0).rstrip(".,;:!?)]}")
        parts = urlsplit(url)
        if parts.username or parts.password or parts.port not in (None, 443):
            continue
        if (parts.hostname or "") in link_hosts:
            return url
    return None


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def notification(env: Envelope, route: Route) -> dict:
    """The ntfy JSON publish body for one admitted envelope."""
    labels = frozenset(env.labels)
    sender = f"{env.origin.get('sender', '?')} ({env.origin.get('kind', '?')})"
    if env.content_type not in TEXT_TYPES:
        title, text, click = env.channel, f"({env.content_type}; open it on a desktop)", None
    elif "secret" in labels:
        title, text, click = env.channel, "(held back: it looks like a secret)", None
    else:
        lines = env.body.split("\n")
        if len(lines) > 1 and lines[0].strip():
            title, text = lines[0].strip(), "\n".join(lines[1:]).strip()
        else:
            title, text = env.channel, env.body.strip()
        click = tap_link(env.body, labels, route.link_hosts)
    message = f"{_clip(text, MESSAGE_CHARS)}\n\nfrom {sender}" if text else f"from {sender}"
    body = {
        "topic": route.topic,
        "title": _clip(title, TITLE_CHARS),
        "message": message,
        "priority": route.priority,
        "tags": ["crossmess"],
    }
    if click:
        body["click"] = click
    return body


def phone_publisher(config: PhoneConfig, timeout: float = 10) -> Publisher:
    """Publishes routed channels to ntfy; other channels pass through untouched."""

    def publish(env: Envelope) -> None:
        route = config.routes.get(env.channel)
        if route is None:
            return
        data = json.dumps(notification(env, route), ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(config.ntfy, data=data, method="POST")
        request.add_header("Content-Type", "application/json")
        if config.token:
            request.add_header("Authorization", f"Bearer {config.token}")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                response.read()
        except (urllib.error.URLError, OSError) as error:
            raise PublishFailed(f"phone ntfy publish to {route.topic!r} failed: {error}") from error

    return publish

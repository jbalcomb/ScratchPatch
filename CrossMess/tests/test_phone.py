"""The phone output: readable ntfy copies of chosen channels, with a tap link only when it's safe."""

import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from crossmess import client
from crossmess.__main__ import main
from crossmess.envelope import Envelope
from crossmess.ntfy import PublishFailed
from crossmess.phone import PhoneConfig, PhoneConfigError, Route, notification, phone_publisher, tap_link

ROUTE = Route("crossmess-flows", frozenset({"docs.google.com"}), 3)
SHEET = "https://docs.google.com/spreadsheets/d/1AbC/edit#gid=0"


def env(body, labels=(), channel="flows", content_type="text/plain"):
    return Envelope(1, "0" * 26, channel, "fanout", "", "", "", content_type, body,
                    origin={"kind": "script", "sender": "flowmaker"}, labels=tuple(labels))


class TapLinkTests(unittest.TestCase):
    def test_allowed_https_host(self):
        self.assertEqual(tap_link(f"done: {SHEET}.", {"has_url"}, ROUTE.link_hosts), SHEET)

    def test_other_hosts_and_schemes_are_not_tappable(self):
        for body in ("https://evil.example/x", "http://docs.google.com/x", "https://docs.google.com.evil.example/x",
                     "https://docs.google.com:8443/x", "https://user@docs.google.com/x"):
            self.assertIsNone(tap_link(body, {"has_url"}, ROUTE.link_hosts), body)

    def test_first_allowed_link_wins_over_an_earlier_other_one(self):
        self.assertEqual(tap_link(f"https://evil.example/ then {SHEET}", set(), ROUTE.link_hosts), SHEET)

    def test_unsafe_labels_disable_every_link(self):
        for label in ("url_userinfo", "url_idn", "url_mixed_script", "url_not_https", "secret", "ai_injection"):
            self.assertIsNone(tap_link(SHEET, {"has_url", label}, ROUTE.link_hosts), label)


class NotificationTests(unittest.TestCase):
    def test_first_line_is_the_title(self):
        n = notification(env(f"Flow 'BofA to budget' succeeded\n42 rows added\n{SHEET}", {"multiline", "has_url"}), ROUTE)
        self.assertEqual(n["topic"], "crossmess-flows")
        self.assertEqual(n["title"], "Flow 'BofA to budget' succeeded")
        self.assertTrue(n["message"].startswith("42 rows added"))
        self.assertTrue(n["message"].endswith("from flowmaker (script)"))
        self.assertEqual(n["click"], SHEET)

    def test_one_line_uses_the_channel_as_title(self):
        n = notification(env("Flow started"), ROUTE)
        self.assertEqual((n["title"], "click" in n), ("flows", False))
        self.assertIn("Flow started", n["message"])

    def test_a_secret_is_held_back(self):
        n = notification(env("key sk-ant-abcdefghijklmnopqrstuvwxyz", {"secret"}), ROUTE)
        self.assertNotIn("sk-ant", json.dumps(n))
        self.assertIn("held back", n["message"])

    def test_images_are_not_sent(self):
        n = notification(env("iVBORw0KGgo=", content_type="image/png"), ROUTE)
        self.assertNotIn("iVBOR", n["message"])

    def test_long_text_is_cut(self):
        n = notification(env("t\n" + "x" * 5000), ROUTE)
        self.assertLess(len(n["message"]), 1600)


class ConfigTests(unittest.TestCase):
    def write(self, text):
        path = Path(tempfile.mkdtemp()) / "phone.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_loads(self):
        c = PhoneConfig.load(self.write('ntfy = "http://127.0.0.1:8180/"\n[channels.flows]\ntopic = "crossmess-flows"\n'
                                        'link_hosts = ["docs.google.com"]\n'))
        self.assertEqual(c.ntfy, "http://127.0.0.1:8180")
        self.assertEqual(c.routes["flows"].link_hosts, frozenset({"docs.google.com"}))

    def test_rejects_bad_values(self):
        for text in ('ntfy = "ftp://x"\n[channels.a]\ntopic = "t"\n',
                     'ntfy = "http://x"\n[channels.a]\ntopic = "bad topic"\n',
                     'ntfy = "http://x"\n[channels.a]\ntopic = "t"\nlink_hosts = ["Docs.Google.com/"]\n',
                     'ntfy = "http://x"\n[channels.a]\ntopic = "t"\npriority = 9\n',
                     'ntfy = "http://x"\n'):
            with self.assertRaises(PhoneConfigError, msg=text):
                PhoneConfig.load(self.write(text))

    def test_other_channels_pass_through(self):
        c = PhoneConfig("http://127.0.0.1:9", None, {"flows": ROUTE})
        phone_publisher(c)(env("x", channel="clip"))  # no route, so no request and no error
        with self.assertRaises(PublishFailed):
            phone_publisher(c, timeout=2)(env("x"))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class GatewayLive(unittest.TestCase):
    """`serve` with phone.toml as a process: devices get the envelope, the phone a readable copy."""

    def test_flow_result_reaches_the_phone(self):
        config, port = Path(tempfile.mkdtemp()), free_port()
        got = []

        class Ntfy(BaseHTTPRequestHandler):
            def do_POST(self):
                got.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        ntfy = ThreadingHTTPServer(("127.0.0.1", 0), Ntfy)
        threading.Thread(target=ntfy.serve_forever, daemon=True).start()
        ntfy_url = f"http://127.0.0.1:{ntfy.server_address[1]}"
        (config / "phone.toml").write_text(f'ntfy = "{ntfy_url}"\n[channels.flows]\ntopic = "crossmess-flows"\n'
                                           'link_hosts = ["docs.google.com"]\n', encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            main(["--config", str(config), "add-sender", "flowmaker", "--kind", "script", "--channels", "flows",
                  "--gateway", f"http://127.0.0.1:{port}", "--out", str(config / "f.json")])
        environ = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src")}
        gateway = subprocess.Popen(
            [sys.executable, "-m", "crossmess", "--config", str(config), "serve", "--port", str(port),
             "--ntfy", ntfy_url, "--data", str(config / "data")],
            env=environ, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            deadline = time.time() + 20
            while True:
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1):
                        break
                except OSError:
                    if time.time() > deadline or gateway.poll() is not None:
                        self.fail(f"gateway didn't start: {gateway.stderr.read().decode() if gateway.poll() else ''}")
                    time.sleep(0.3)
            client.send(client.Credentials.load(config / "f.json"), "flows",
                        f"Flow 'BofA to budget' succeeded\n42 rows added\n{SHEET}", ttl_s=86400)
        finally:
            gateway.terminate()
            gateway.wait(10)
            ntfy.shutdown()

        paths = sorted(p for p, _ in got)
        self.assertEqual(paths, ["/", "/flows"])
        phone = next(b for p, b in got if p == "/")
        self.assertEqual((phone["topic"], phone["title"], phone["click"]),
                         ("crossmess-flows", "Flow 'BofA to budget' succeeded", SHEET))


if __name__ == "__main__":
    unittest.main()
